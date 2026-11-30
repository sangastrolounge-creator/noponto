"""Emenda Constitucional 141/2026 (fim da escala 6x1), só para o Brasil: a jornada máxima e o
divisor do valor da hora pela DATA, para o sistema continuar certo antes, durante e depois da
transição, sem ninguém precisar trocar nada na véspera.

- até 15/12/2026: 44 horas por semana, divisor 220 (CLT art. 58; Súmula 431 do TST);
- de 16/12/2026 a 15/12/2027: 42 horas, divisor 210 (EC 141, art. 6º, I);
- de 16/12/2027 em diante: 40 horas, divisor 200 (EC 141, art. 6º, II).

Quem já tem jornada menor fica como está (art. 4º): o divisor efetivo é o menor entre o da
ficha e o da data. A semana que atravessa uma mudança tem o limite proporcional aos dias de cada
regra (a de 14 a 20/12/2026: 2 dias de 44 h e 5 de 42 h)."""
from datetime import date, timedelta

FASES = (  # (a partir de, minutos na semana, horas no mês)
    (date(2027, 12, 16), 40 * 60, 200),
    (date(2026, 12, 16), 42 * 60, 210),
    (date.min, 44 * 60, 220),
)
INICIO = FASES[1][0]


def _fase(d: date) -> tuple:
    return next(f for f in FASES if d >= f[0])


def limite_dia(d: date) -> int:
    """Limite da semana (em minutos) que vale no dia `d`."""
    return _fase(d)[1]


def divisor(d: date) -> int:
    """Horas por mês do trabalhador de jornada cheia no dia `d` (220, 210 ou 200)."""
    return _fase(d)[2]


def limite_da_semana(segunda: date) -> int:
    """Limite (em minutos) da semana que começa em `segunda`: proporcional aos dias de cada regra."""
    return round(sum(limite_dia(segunda + timedelta(days=i)) for i in range(7)) / 7)


def jornada_efetiva(jornada_mensal: int | None, d: date) -> int:
    """Divisor do valor da hora de quem tem `jornada_mensal` na ficha, no dia `d`."""
    return min(jornada_mensal or 220, divisor(d))


def fmt_limite(minutos: int) -> str:
    h, m = divmod(minutos, 60)
    return f"{h}h{m:02d}"


def jornada_dia_max(d: date) -> int | None:
    """Maior turno do dia, em minutos, sem norma coletiva: nenhum limite novo antes de 16/12/2026;
    8h24 até 15/12/2027 (liminar do STF de 12/11/2026: 42 h em 5 dias) e 8 h depois (art. 7º, XIII)."""
    if d < INICIO:
        return None
    return 8 * 60 + 24 if d < FASES[0][0] else 8 * 60


def fator_hora(d: date) -> tuple[int, int] | None:
    """Para quem ganha por hora: (divisor antes, divisor depois) da mudança que começa em `d`, ou None.
    O valor da hora sobe na mesma proporção para o salário do mês não cair (EC 141, art. 2º)."""
    for i, (desde, _, h) in enumerate(FASES[:-1]):
        if d == desde:
            return FASES[i + 1][2], h
    return None


def proxima_mudanca(hoje: date, dias: int = 60) -> date | None:
    """Data da próxima etapa da EC 141 nos próximos `dias` dias, se houver."""
    for desde, _, _ in reversed(FASES[:-1]):
        if hoje < desde <= hoje + timedelta(days=dias):
            return desde
    return None
