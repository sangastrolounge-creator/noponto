"""Problemas de ponto resolvidos em lote e regras automáticas do ponto.

- Saída esquecida: o dia tem entrada sem saída. O horário sugerido é o fim da escala; o gestor
  confere, muda se precisar e lança vários de uma vez.
- Saída esquecida (regra): X min depois do fim da escala, quem não bateu a saída recebe um lembrete
  e o gestor um alerta. O sistema não marca a saída sozinho (Portaria 671, art. 74, II): o gestor
  lança, com o horário do fim da escala sugerido. Saídas automáticas antigas continuam na lista.
- Entrada antecipada (regra): a entrada feita mais de X min antes do turno é registrada (a Portaria
  proíbe restringir o horário, art. 74, I) e fica "para conferir" (`batidas.conferida = False`): o
  gestor mantém o horário marcado ou considera a partir de outro, com a marcação original
  desconsiderada e o motivo registrado.
- Hora extra só com autorização (Brasil, regra): a extra de um dia já encerrado sem autorização fica
  aqui. O gestor paga inteira ou informa quanto pagar; o resto fica fora da extra como tempo
  particular (CLT, art. 4º, §2º), com o motivo. Quem está em hora extra agora aparece em cima, com
  Autorizar e Pedir para encerrar."""
from datetime import date, datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import apuracao, paises, push, regras
from . import db as banco
from . import extra as horas_extra
from .core import HORA_RE, avisar, exigir_csrf, gestor_logado, ir, pode, render
from .db import Batida, ExtraDecisao, Turno, Usuario, get_db

rota = APIRouter()
CSRF = [Depends(exigir_csrf)]
DIAS_PARA_TRAS = 14


def problemas(db: Session, e) -> list[dict]:
    """Saídas esquecidas e saídas automáticas para conferir, dos últimos 14 dias."""
    agora_l = regras.agora_local(e)
    hoje = agora_l.date()
    fechado = apuracao.fechado_ate(db, e)
    ini = hoje - timedelta(days=DIAS_PARA_TRAS)
    if fechado and fechado >= ini:
        ini = fechado + timedelta(days=1)
    por_dia: dict[tuple[int, object], list[Batida]] = {}
    for b in db.scalars(select(Batida).where(Batida.empresa_id == e.id, Batida.dia >= ini,
                                             regras.VALIDA).order_by(Batida.momento)):
        por_dia.setdefault((b.usuario_id, b.dia), []).append(b)
    pessoas = {u.id: u for u in db.scalars(select(Usuario).where(Usuario.empresa_id == e.id))}
    turnos = {(t.usuario_id, t.data): t for t in db.scalars(select(Turno).where(
        Turno.empresa_id == e.id, Turno.data >= ini, Turno.folga.is_(False)))}
    lista = []
    for (uid, dia), bats in sorted(por_dia.items(), key=lambda x: (x[0][1], pessoas[x[0][0]].nome)):
        u, t = pessoas.get(uid), turnos.get((uid, dia))
        ultima = bats[-1]
        if ultima.tipo == "entrada":
            ent_l = regras.para_local(e, ultima.momento)
            fim_l = regras.intervalo(t)[1] if t else None
            # ainda trabalhando: turno não acabou, ou sem escala e entrada há menos de 12 h
            trabalhando = (fim_l and fim_l > agora_l) or (not fim_l and agora_l - ent_l < timedelta(hours=12))
            if not trabalhando:
                sugestao = fim_l if fim_l and fim_l > ent_l else None
                lista.append({"chave": f"s-{uid}-{dia.isoformat()}", "tipo": "sem_saida", "u": u,
                              "dia": dia, "entrada": ent_l, "turno": t, "sugestao": sugestao})
        for i, b in enumerate(bats):
            if b.tipo == "entrada" and not b.conferida and not b.manual and b.origem != "auto":
                antes = bats[i - 1] if i else None
                if antes is not None and antes.tipo == "saida":   # volta do intervalo antes de completá-lo
                    fim_int = (regras.para_local(e, antes.momento) + timedelta(minutes=t.intervalo_min)
                               if t and t.intervalo_min else None)
                    lista.append({"chave": f"e-{b.id}", "tipo": "volta_intervalo", "u": u, "dia": dia,
                                  "entrada": regras.para_local(e, b.momento), "turno": t,
                                  "sugestao": regras.para_local(e, b.momento), "batida": b, "inicio": fim_int,
                                  "saiu": regras.para_local(e, antes.momento)})
                    continue
                lista.append({"chave": f"e-{b.id}", "tipo": "antecipada", "u": u, "dia": dia,
                              "entrada": regras.para_local(e, b.momento), "turno": t,
                              "sugestao": regras.para_local(e, b.momento), "batida": b,
                              "inicio": regras.intervalo(t)[0] if t else None})
            if b.origem == "auto" and not b.conferida:
                lista.append({"chave": f"a-{b.id}", "tipo": "auto", "u": u, "dia": dia,
                              "entrada": None, "turno": t, "sugestao": regras.para_local(e, b.momento),
                              "batida": b})
    if paises.e_brasil(e) and e.extra_so_autorizada:
        for r in paises.regras_de(e).apurar(db, e, ini, hoje):
            for x in r["dias"]:
                if x.get("extra_pendente"):
                    lista.append({"chave": f"x-{r['u'].id}-{x['dia'].isoformat()}", "tipo": "extra",
                                  "u": r["u"], "dia": x["dia"], "turno": x["turno"], "extra": x["extra"],
                                  "trabalhado": x["trabalhado"], "previsto": x["previsto"], "sugestao": None})
    return lista


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _hora_no_dia(base: datetime, hora: str, depois_de: datetime | None) -> datetime:
    h, m = map(int, hora.split(":"))
    alvo = base.replace(hour=h, minute=m, second=0, microsecond=0)
    if depois_de and alvo <= depois_de:
        alvo += timedelta(days=1)   # saída depois da meia-noite
    return alvo


# ------------------------------------------------------------------ telas
@rota.get("/painel/ponto/problemas")
def tela(request: Request, u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    extra = {}
    if e.pais == "US":   # Califórnia: respostas das pausas de descanso
        from .paises.us import descanso
        extra = dict(descansos=descanso.para_revisar(db, e), pausas_ca=descanso.ativo(e),
                     RESPOSTAS_PAUSA=descanso.RESPOSTAS)
    br = paises.e_brasil(e)
    if br and e.extra_so_autorizada:
        extra.update(em_extra=horas_extra.em_extra_agora(db, e), hoje=regras.hoje(e),
                     equipe=list(db.scalars(select(Usuario).where(
                         Usuario.empresa_id == e.id, Usuario.ativo.is_(True)).order_by(Usuario.nome))))
    return render(request, "painel_problemas.html", u=u, e=e, aba="ponto", br=br, hhmm=_hhmm,
                  lista=problemas(db, e), regras_dono=pode(u, "dono"), **extra)


@rota.post("/painel/ponto/problemas", dependencies=CSRF)
async def resolver(request: Request, u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    form = await request.form()
    feitos = erros = 0
    agora_l = regras.agora_local(e)
    for p in problemas(db, e):
        if not form.get(f"sel_{p['chave']}"):
            continue
        hora = str(form.get(f"hora_{p['chave']}", "")).strip()
        if not HORA_RE.match(hora):
            erros += 1
            continue
        if p["tipo"] == "extra":
            h, m = map(int, hora.split(":"))
            pagar, motivo = h * 60 + m, str(form.get(f"motivo_{p['chave']}", "")).strip()[:300]
            if pagar > p["extra"] or (pagar < p["extra"] and len(motivo) < 3):
                erros += 1
                continue
            situacao = "paga" if pagar == p["extra"] else "particular"
            db.add(ExtraDecisao(empresa_id=e.id, usuario_id=p["u"].id, dia=p["dia"], situacao=situacao,
                                pagar_min=pagar, motivo=motivo, por=u.nome, em=banco.agora()))
            regras.registrar(db, e.id, u.nome, "hora extra conferida",
                             f"{p['u'].nome}, {p['dia']:%d/%m}: extra de {regras.fmt_min(p['extra'])}, "
                             f"paga {regras.fmt_min(pagar)}" + (f". Tempo particular: {motivo}" if motivo else "."))
            feitos += 1
            continue
        if p["tipo"] in ("antecipada", "volta_intervalo"):
            b = p["batida"]
            nome_ev = "entrada antecipada" if p["tipo"] == "antecipada" else "volta do intervalo antecipada"
            if hora == p["sugestao"].strftime("%H:%M"):
                b.conferida = True
                regras.registrar(db, e.id, u.nome, f"{nome_ev} mantida",
                                 f"{p['u'].nome}, {p['dia']:%d/%m}, entrada às {hora}.")
            else:
                quando = _hora_no_dia(p["sugestao"], hora, None)
                if quando < p["sugestao"] or quando > agora_l or quando - p["sugestao"] > timedelta(hours=12):
                    erros += 1
                    continue
                b.anulada, b.anulada_por, b.anulada_em = True, u.nome, banco.agora()
                b.conferida = True
                regras.lancar_manual(db, p["u"], "entrada", quando,
                                     f"{nome_ev.capitalize()} considerada a partir de {hora} por {u.nome} "
                                     f"(marcada às {p['sugestao']:%H:%M})")
                regras.registrar(db, e.id, u.nome, f"{nome_ev} ajustada",
                                 f"{p['u'].nome}, {p['dia']:%d/%m}: marcada às {p['sugestao']:%H:%M}, "
                                 f"considerada a partir de {hora}.")
        elif p["tipo"] == "sem_saida":
            quando = _hora_no_dia(p["entrada"], hora, p["entrada"])
            if quando > agora_l or quando - p["entrada"] > timedelta(hours=18):
                erros += 1
                continue
            regras.lancar_manual(db, p["u"], "saida", quando,
                                 f"Correção em lote por {u.nome}: saída esquecida")
            regras.registrar(db, e.id, u.nome, "saída esquecida lançada",
                             f"{p['u'].nome}, {p['dia']:%d/%m}, saída às {quando:%H:%M}.")
        else:
            b = p["batida"]
            if hora == p["sugestao"].strftime("%H:%M"):
                b.conferida = True
                regras.registrar(db, e.id, u.nome, "saída automática conferida",
                                 f"{p['u'].nome}, {p['dia']:%d/%m}, {hora}.")
            else:
                ent = db.scalar(select(Batida).where(
                    Batida.usuario_id == b.usuario_id, Batida.tipo == "entrada", regras.VALIDA,
                    Batida.momento < b.momento).order_by(Batida.momento.desc()).limit(1))
                ent_l = regras.para_local(e, ent.momento) if ent else None
                quando = _hora_no_dia(ent_l or p["sugestao"], hora, ent_l)
                if quando > agora_l:
                    erros += 1
                    continue
                b.anulada, b.anulada_por, b.anulada_em = True, u.nome, banco.agora()
                b.conferida = True
                regras.lancar_manual(db, p["u"], "saida", quando,
                                     f"Correção por {u.nome}: saída automática trocada")
                regras.registrar(db, e.id, u.nome, "saída automática corrigida",
                                 f"{p['u'].nome}, {p['dia']:%d/%m}: {p['sugestao']:%H:%M} → {quando:%H:%M}.")
        feitos += 1
    db.commit()
    if feitos:
        avisar(request, f"{feitos} problema(s) resolvido(s). {erros} com horário inválido ficaram na lista."
               if erros else f"{feitos} problema(s) resolvido(s).")
    else:
        avisar(request, "Marque os problemas que quer resolver e confira o horário." if not erros
               else "Confira os horários: a saída precisa ser depois da entrada e não pode estar no futuro. "
               "Na hora extra, o valor a pagar não pode passar da extra do dia e, se for menor, escreva o motivo.",
               "erro")
    return ir("/painel/ponto/problemas")


def _pessoa(db: Session, e, usuario_id: str) -> Usuario | None:
    p = db.get(Usuario, int(usuario_id)) if str(usuario_id).isdigit() else None
    return p if p and p.empresa_id == e.id else None


@rota.post("/painel/ponto/extra/autorizar", dependencies=CSRF)
def autorizar_extra(request: Request, tarefas: BackgroundTasks, usuario_id: str = Form(""), data: str = Form(""),
                    u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    p = _pessoa(db, e, usuario_id)
    try:
        dia = date.fromisoformat(data)
    except ValueError:
        dia = None
    if not paises.e_brasil(e) or not p or not dia or dia < regras.hoje(e) - timedelta(days=1):
        avisar(request, "Escolha o funcionário e o dia (hoje ou depois).", "erro")
        return ir("/painel/ponto/problemas#extra")
    db.add(ExtraDecisao(empresa_id=e.id, usuario_id=p.id, dia=dia, situacao="autorizada", por=u.nome,
                        em=banco.agora()))
    regras.registrar(db, e.id, u.nome, "hora extra autorizada", f"{p.nome}, {dia:%d/%m}.")
    db.commit()
    tarefas.add_task(push.avisar_usuarios, [(p.id, "Hora extra autorizada",
                                             f"O gestor autorizou hora extra para você em {dia:%d/%m}.")])
    avisar(request, f"Hora extra de {p.nome} autorizada para {dia:%d/%m}.")
    return ir("/painel/ponto/problemas#extra")


@rota.post("/painel/ponto/extra/encerrar", dependencies=CSRF)
def pedir_encerrar(request: Request, tarefas: BackgroundTasks, usuario_id: str = Form(""),
                   u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    p = _pessoa(db, e, usuario_id)
    if not p:
        avisar(request, "Funcionário não encontrado.", "erro")
        return ir("/painel/ponto/problemas#extra")
    regras.registrar(db, e.id, u.nome, "pedido para encerrar o expediente", f"{p.nome}: hora extra não autorizada.")
    db.commit()
    tarefas.add_task(push.avisar_usuarios, [(p.id, "Encerre o expediente",
                                             "Sua jornada de hoje terminou e a hora extra não foi autorizada. "
                                             "Bata a saída.")])
    avisar(request, f"{p.nome} recebeu o pedido para bater a saída.")
    return ir("/painel/ponto/problemas#extra")


@rota.post("/painel/config/regras-ponto", dependencies=CSRF)
def regras_ponto(request: Request, entrada_antecipada_min: str = Form("0"), saida_auto_min: str = Form("0"),
                 aviso_extra_min: str = Form("0"), intervalo_antecipado_min: str = Form("0"),
                 extra_so_autorizada: str = Form(""), janela_ponto_min: str = Form(""),
                 u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    vals = [entrada_antecipada_min.strip() or "0", saida_auto_min.strip() or "0", aviso_extra_min.strip() or "0",
            intervalo_antecipado_min.strip() or "0", janela_ponto_min.strip() or str(e.janela_ponto_min)]
    if not all(v.isdigit() and int(v) <= 720 for v in vals):
        avisar(request, "Use minutos entre 0 e 720 (0 = desligado).", "erro")
        return ir("/painel/ponto/problemas#regras")
    if int(vals[4]) > 240:
        avisar(request, "A janela de cada marcação vai de 0 a 240 minutos.", "erro")
        return ir("/painel/ponto/problemas#regras")
    (e.entrada_antecipada_min, e.saida_auto_min, e.aviso_extra_min, e.intervalo_antecipado_min,
     e.janela_ponto_min) = map(int, vals)
    if paises.e_brasil(e):
        e.extra_so_autorizada = bool(extra_so_autorizada)
    regras.registrar(db, e.id, u.nome, "regras automáticas do ponto",
                     f"Sinalizar entrada mais de {e.entrada_antecipada_min} min antes (0 = desligado); "
                     f"volta do intervalo mais de {e.intervalo_antecipado_min} min antes (0 = desligado); "
                     f"avisar saída esquecida {e.saida_auto_min} min depois do fim (0 = 60 min); "
                     f"hora extra só com autorização: {'sim' if e.extra_so_autorizada else 'não'}; "
                     f"janela de cada marcação: {e.janela_ponto_min} min (0 = só a ordem).")
    db.commit()
    avisar(request, "Regras do ponto salvas.")
    return ir("/painel/ponto/problemas#regras")
