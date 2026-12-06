"""Apuração do período pelas regras do Paraguai (Código do Trabalho, Lei 213/93). Tudo em minutos.

- O tipo de jornada sai das marcações do dia, não do contrato: diurna (só entre 6h e 20h), noturna
  (só entre 20h e 6h) ou mista (parte de cada). Limites por dia e por semana em __init__.JORNADA:
  diurna 8 h e 48 h, noturna 7 h e 42 h, mista 7,5 h e 45 h.
- Hora extra: o que passa do limite do dia, e o que passa do limite da semana (contado em ordem, no
  dia em que acontece). Na semana vale o limite mais baixo entre os tipos de jornada trabalhados nela.
- Feriado nacional: todas as horas trabalhadas entram como extra de 100% (extra_especial); em dia
  útil, a extra é de 50% (extra_normal).
- A hora extra é excepcional: o período marca quem fez extra em 3 semanas ou mais (extra_recorrente),
  para o gestor registrar o motivo e o MTESS não ler como jornada normal disfarçada.
- Sem banco de horas, DSR nem hora noturna reduzida (o noturno é só contado, em minutos)."""
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import regras
from ...db import Ausencia, Batida, Empresa, Fechamento, FechamentoLinha, Feriado, Turno, Usuario
from ...regras import VALIDA

NOITE_INI_H, NOITE_FIM_H = 20, 6
SEMANAS_RECORRENTE = 3

CHAVES = ("previsto", "trabalhado", "regular", "extra_normal", "extra_especial", "noturno", "feriado_min",
          "debito", "faltas", "falta_min", "dias_ausencia")


# Campos do Brasil que a tela comum do fechamento lê: no Paraguai não existem (sem banco de horas,
# DSR nem sobreaviso), então vão zerados.
SEM_EFEITO = dict(ajustes=0, dsr_extras=0, dsr_perdidos=0, dsr_perdido_min=0, intervalo_suprimido=0,
                  saldo_anterior=0, saldo_periodo=0, saldo_final=0, sobreaviso=0)


def limites():
    from . import JORNADA
    return JORNADA


def minutos_noturnos(e: Empresa, ini: datetime, fim: datetime) -> int:
    """Minutos entre 20h e 6h (horário local) dentro de um período de trabalho (em UTC)."""
    a, b = regras.para_local(e, ini), regras.para_local(e, fim)
    total, d = 0, a.date() - timedelta(days=1)
    while d <= b.date():
        n_ini = datetime.combine(d, datetime.min.time()) + timedelta(hours=NOITE_INI_H)
        n_fim = n_ini + timedelta(hours=24 - NOITE_INI_H + NOITE_FIM_H)
        total += max(0, int((min(b, n_fim) - max(a, n_ini)).total_seconds() // 60))
        d += timedelta(days=1)
    return total


def tipo_jornada(trabalhado: int, noturno: int) -> str:
    """diurna, noturna ou mista, pelos minutos do dia."""
    if trabalhado <= 0:
        return ""
    if noturno <= 0:
        return "diurna"
    if noturno >= trabalhado:
        return "noturna"
    return "mista"


def dividir_dia(tipo: str, minutos: int, normais_semana: int, limite_semana: int) -> tuple[int, int]:
    """(normais, extra) do dia: o limite do dia e depois o que falta para o limite da semana."""
    if minutos <= 0:
        return 0, 0
    dia_max = limites()[tipo][0]
    normais = min(minutos, dia_max)
    cabe = max(0, limite_semana - normais_semana)
    normais = min(normais, cabe)
    return normais, minutos - normais


def ausencias_por_dia(db: Session, e: Empresa, ini: date, fim: date) -> dict:
    mapa = {}
    for a in db.scalars(select(Ausencia).where(
            Ausencia.empresa_id == e.id, Ausencia.situacao == "aprovado",
            Ausencia.inicio <= fim, Ausencia.fim >= ini)):
        d = max(a.inicio, ini)
        while d <= min(a.fim, fim):
            mapa[(a.usuario_id, d)] = a
            d += timedelta(days=1)
    return mapa


def apurar(db: Session, e: Empresa, ini: date, fim: date, usuario_id: int | None = None) -> list[dict]:
    """Uma entrada por funcionário, com o dia a dia e os totais do período.

    Dias da semana anteriores a `ini` entram só na conta do limite semanal."""
    from . import inicio_semana
    agora_l = regras.agora_local(e)
    fim = min(fim, regras.hoje(e))
    ini0 = inicio_semana(e, ini)
    filtro_u = [Usuario.empresa_id == e.id]
    if usuario_id:
        filtro_u.append(Usuario.id == usuario_id)
    pessoas = {u.id: u for u in db.scalars(select(Usuario).where(*filtro_u))}
    turnos = {(t.usuario_id, t.data): t for t in db.scalars(select(Turno).where(
        Turno.empresa_id == e.id, Turno.data.between(ini0, fim)))}
    batidas: dict[tuple[int, date], list[Batida]] = {}
    for b in db.scalars(select(Batida).where(
            Batida.empresa_id == e.id, Batida.dia.between(ini0, fim), VALIDA).order_by(Batida.momento)):
        batidas.setdefault((b.usuario_id, b.dia), []).append(b)
    feriados = {f.data: f.nome for f in db.scalars(select(Feriado).where(
        Feriado.empresa_id == e.id, Feriado.data.between(ini0, fim)))}
    ausencias = ausencias_por_dia(db, e, ini0, fim)

    com_movimento = {uid for uid, d in list(turnos) + list(batidas) + list(ausencias) if d >= ini}
    resultado = []
    for uid, u in pessoas.items():
        if uid not in com_movimento and not (u.ativo and u.na_escala):
            continue
        tot = {k: 0 for k in CHAVES} | dict(incompletos=0, sem_intervalo=0)
        dias, semanas_extra = [], set()
        semana, normais_semana, limite_semana = None, 0, 0
        d = ini0
        while d <= fim:
            no_periodo = d >= ini
            if inicio_semana(e, d) != semana:
                semana, normais_semana = inicio_semana(e, d), 0
                limite_semana = limites()["diurna"][1]
            t, bats = turnos.get((uid, d)), batidas.get((uid, d), [])
            feriado, aus = feriados.get(d), ausencias.get((uid, d))
            pares, aberta, trabalhado, noturno = [], None, 0, 0
            for b in bats:
                if b.tipo == "entrada":
                    if aberta:
                        pares.append((aberta, None))
                    aberta = b
                else:
                    pares.append((aberta, b))
                    if aberta:
                        trabalhado += int((b.momento - aberta.momento).total_seconds() // 60)
                        noturno += minutos_noturnos(e, aberta.momento, b.momento)
                    aberta = None
            andamento = False
            if aberta:
                pares.append((aberta, None))
                andamento = regras.banco.agora() - aberta.momento < timedelta(hours=18)
            incompleto = any(p[0] is None or p[1] is None for p in pares) and not andamento
            obs = []
            trabalha = bool(t and not t.folga) and not feriado and not aus
            intervalo = (t.intervalo_min or 0) if t and not t.folga else 0
            direto = (intervalo and len(pares) == 1 and not incompleto and not andamento and trabalhado > 360)
            if direto and e.intervalo_obrigatorio:
                obs.append("intervalo não batido")
                if no_periodo:
                    tot["sem_intervalo"] += 1
            if direto and e.intervalo_auto:
                noturno = int(noturno * (trabalhado - intervalo) / trabalhado + 0.5)
                trabalhado -= intervalo
                obs.append(f"intervalo de {intervalo} min descontado")
            conta = 0 if andamento else trabalhado
            noturno = min(noturno, conta) if conta else 0
            tipo = tipo_jornada(conta, noturno)
            reg = extra = especial = 0
            if conta and feriado:
                especial = conta
            elif conta:
                limite_semana = min(limite_semana, limites()[tipo][1])
                reg, extra = dividir_dia(tipo, conta, normais_semana, limite_semana)
                normais_semana += reg
            if not no_periodo:
                d += timedelta(days=1)
                continue
            if extra or especial:
                semanas_extra.add(semana)
            if tipo:
                obs.append(f"jornada {tipo}")
            if extra:
                obs.append(f"extra {regras.fmt_min(extra)} (50%)")
            if especial:
                obs.append(f"feriado trabalhado: {regras.fmt_min(especial)} (100%)")
            if noturno:
                obs.append(f"{regras.fmt_min(noturno)} noturnas")
            previsto = regras.minutos_turno(t) if trabalha else 0
            falta = bool(trabalha and not bats and regras.intervalo(t)[1] < agora_l)
            debito = 0
            if trabalha and not (falta or andamento or incompleto):
                debito = max(previsto - trabalhado, 0)
                if debito <= e.tolerancia_dia_min:
                    debito = 0
            if feriado:
                obs.append(f"feriado: {feriado}")
                tot["feriado_min"] += conta
            if aus:
                obs.append("ausência")
                tot["dias_ausencia"] += 1
            if falta:
                obs.append("não compareceu")
                tot["faltas"] += 1
                tot["falta_min"] += previsto
            if incompleto:
                obs.append("falta batida")
                tot["incompletos"] += 1
            if andamento:
                obs.append("trabalhando")
            if any(b.manual for b in bats):
                obs.append("batida lançada à mão")
            if not falta:
                tot["previsto"] += previsto
            tot["trabalhado"] += conta
            tot["regular"] += reg
            tot["extra_normal"] += extra
            tot["extra_especial"] += especial
            tot["noturno"] += noturno
            tot["debito"] += debito
            dias.append(dict(dia=d, turno=t, feriado=feriado, ausencia=aus, pares=pares, tipo=tipo,
                             trabalhado=trabalhado, previsto=previsto, regular=reg, extra=extra,
                             extra_especial=especial, noturno=noturno, debito=debito, falta=falta, obs=obs,
                             especial=bool((t and t.folga) or feriado)))
            d += timedelta(days=1)
        semanas = len(semanas_extra)
        resultado.append(dict(u=u, dias=dias, semanas_com_extra=semanas,
                              extra_recorrente=semanas >= SEMANAS_RECORRENTE, **tot, **SEM_EFEITO))
    resultado.sort(key=lambda r: r["u"].nome.lower())
    return resultado


def fechar(db: Session, e: Empresa, ini: date, fim: date, autor: str) -> Fechamento:
    f = Fechamento(empresa_id=e.id, inicio=ini, fim=fim, criado_por=autor, criado_em=regras.banco.agora(),
                   pct_noturno=e.pct_noturno, pct_feriado=100)
    for r in apurar(db, e, ini, fim):
        f.linhas.append(FechamentoLinha(empresa_id=e.id, usuario_id=r["u"].id, **{k: r[k] for k in CHAVES}))
    db.add(f)
    db.flush()
    return f
