"""Regras do Paraguai (em preparo): Código do Trabalho (Lei 213/93), feriados da Lei 7.544/2025.

Fase 1 do plano: o país existe, com moeda, idioma, fuso, limites de jornada e calendário, mas fica
fora das telas (paises.EM_PREPARO) até a apuração própria ficar pronta. Nenhuma empresa pode ser
posta no Paraguai antes disso, para não cair nas regras do Brasil.

Jornada (Código do Trabalho): diurna das 6h às 20h, até 8 h por dia e 48 h por semana; noturna das
20h às 6h, até 7 h e 42 h; mista, até 7,5 h e 45 h. Hora extra com 50% em dia útil e 100% em
feriado. Sem banco de horas até um advogado confirmar."""
from ...apuracao import inicio_semana as _inicio_semana_br
from ...apuracao import periodo_aberto as _periodo_aberto_br
from . import calendario, escala_justa, menores, salario_minimo  # noqa: F401

CODIGO = "PY"
NOME = "Paraguai"
MOEDA = "PYG"          # guarani, sem centavos
IDIOMA = "es"
FUSO = "America/Asuncion"
COBRANCA = ""          # a decidir: Stripe da empresa americana ou meio local

# Jornada máxima por tipo, em minutos: (por dia, por semana)
JORNADA = {"diurna": (480, 2880), "noturna": (420, 2520), "mista": (450, 2700)}
NOTURNO = ("20:00", "06:00")
EXTRA_PCT = {"util": 50, "feriado": 100}
SEMANA_LIMITE_MIN = JORNADA["diurna"][1]   # 48 h


def semana_limite_min(d=None):
    """48 h na jornada diurna (o limite da noturna e da mista entra na apuração, Fase 3)."""
    return SEMANA_LIMITE_MIN


def feriados(ano):
    return calendario.feriados_nacionais(ano)


def facultativos(ano):
    return calendario.facultativos(ano)


def comemorativas(ano):
    return calendario.comemorativas(ano)


def inicio_semana(e, d):
    return _inicio_semana_br(e, d)


def periodo_aberto(db, e):
    return _periodo_aberto_br(db, e)


def periodo_sugerido(db, e):
    """Mês civil: do início do período aberto até o fim daquele mês (ou até hoje)."""
    from datetime import timedelta
    ini, hoje = _periodo_aberto_br(db, e)
    fim_mes = (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return ini, min(fim_mes, hoje)


CHAVES_RESUMO = ("trabalhado", "noturno", "extra_normal", "extra_especial", "falta_min", "faltas")
TIPOS_PEDIDO_AUSENCIA = ("atestado", "ferias", "abono", "outro")


def ao_reabrir(db, f):
    """Nada além do que o fechamento comum já desfaz."""


def apurar(db, e, ini, fim, usuario_id=None):
    raise NotImplementedError("Paraguai em preparo: a apuração entra na Fase 3.")


def fechar(db, e, ini, fim, autor):
    raise NotImplementedError("Paraguai em preparo: o fechamento entra na Fase 3.")


def calcular_folha(*args, **kwargs):
    raise NotImplementedError("Folha do Paraguai fica com o contador; o Data Worke entrega os dados do ponto.")


def alertas_folha(*args, **kwargs):
    return []
