"""Férias e aguinaldo no Paraguai (Código do Trabalho, Lei 213/93), para conferência do gestor.

Férias: o direito nasce a cada ano completo de casa (aniversário da admissão) e cresce com o tempo:
até 5 anos, 12 dias úteis; de 5 a 10 anos, 18; mais de 10 anos, 30. Dia útil aqui é qualquer dia que
não seja domingo nem feriado nacional. Cada período precisa ser concedido até 31 de março do ano
seguinte ao aniversário; o sistema avisa 60 dias antes.

Aguinaldo: um doze avos do que a pessoa ganhou no ano civil, pago até 31 de dezembro; quem não
completou o ano recebe proporcional aos meses trabalhados. Aqui é estimado pelo salário mensal da
ficha (sem extras nem comissões), acumulado até hoje: serve para conferir o que o contador calcular."""
from datetime import date, timedelta

from sqlalchemy import select

AVISO_DIAS = 60


def dias_de_direito(anos: int) -> int:
    """Dias úteis de férias pelo ano de casa completado (1º, 2º, ...)."""
    if anos < 1:
        return 0
    if anos <= 5:
        return 12
    if anos <= 10:
        return 18
    return 30


def aniversario(admissao: date, anos: int) -> date:
    try:
        return admissao.replace(year=admissao.year + anos)
    except ValueError:                       # 29 de fevereiro
        return admissao.replace(year=admissao.year + anos, day=28)


def periodos(admissao: date, ate: date) -> list[dict]:
    """Um período por ano completo de casa até `ate`: {anos, completou, dias, prazo}."""
    lista, k = [], 1
    while True:
        fim = aniversario(admissao, k)
        if fim > ate:
            break
        lista.append({"anos": k, "completou": fim, "dias": dias_de_direito(k),
                      "prazo": date(fim.year + 1, 3, 31)})
        k += 1
    return lista


def dias_uteis(ini: date, fim: date, feriados: set) -> int:
    n, d = 0, ini
    while d <= fim:
        if d.weekday() != 6 and d not in feriados:
            n += 1
        d += timedelta(days=1)
    return n


def saldo(admissao: date, hoje: date, usados: int) -> list[dict]:
    """Períodos com o que falta tirar: os dias usados abatem dos períodos mais antigos primeiro."""
    resto, saida = usados, []
    for p in periodos(admissao, hoje):
        uso = min(resto, p["dias"])
        resto -= uso
        falta = p["dias"] - uso
        venc = (p["prazo"] - hoje).days
        saida.append(p | {"usados": uso, "falta": falta,
                          "situacao": "" if not falta else "vencido" if venc < 0
                          else "vence" if venc <= AVISO_DIAS else "aberto"})
    return saida


def meses_no_ano(admissao: date | None, saida: date | None, ano: int, ate: date | None = None) -> float:
    """Meses trabalhados no ano civil (fração por dias de 30), para o aguinaldo proporcional."""
    ini = max(admissao or date(ano, 1, 1), date(ano, 1, 1))
    fim = min(saida or date(ano, 12, 31), ate or date(ano, 12, 31), date(ano, 12, 31))
    if fim < ini:
        return 0.0
    meses = (fim.year - ini.year) * 12 + fim.month - ini.month
    dias = fim.day - ini.day + 1
    return max(0.0, min(12.0, meses + dias / 30))


def aguinaldo(salario_mensal: int, admissao: date | None, saida: date | None, ano: int,
              ate: date | None = None) -> int:
    """Estimativa: salário mensal × meses trabalhados no ano ÷ 12 (mesma unidade do salário)."""
    return round(salario_mensal * meses_no_ano(admissao, saida, ano, ate) / 12)


def situacao(db, e, hoje: date) -> list[dict]:
    """Por funcionário ativo com data de admissão: férias por período e aguinaldo do ano."""
    from ...db import Ausencia, Feriado, Usuario
    feriados = {f.data for f in db.scalars(select(Feriado).where(Feriado.empresa_id == e.id))}
    saida = []
    for u in db.scalars(select(Usuario).where(Usuario.empresa_id == e.id, Usuario.ativo.is_(True),
                                              Usuario.papel == "funcionario")):
        if not u.data_admissao:
            continue
        usados = sum(dias_uteis(a.inicio, a.fim, feriados) for a in db.scalars(select(Ausencia).where(
            Ausencia.usuario_id == u.id, Ausencia.tipo == "ferias", Ausencia.situacao == "aprovado")))
        per = saldo(u.data_admissao, hoje, usados)
        saida.append({"u": u, "periodos": per, "falta": sum(p["falta"] for p in per),
                      "alerta": [p for p in per if p["situacao"] in ("vence", "vencido")],
                      "aguinaldo": aguinaldo(u.salario_centavos or 0, u.data_admissao, u.desligado_em, hoje.year, hoje)})
    saida.sort(key=lambda x: x["u"].nome.lower())
    return saida
