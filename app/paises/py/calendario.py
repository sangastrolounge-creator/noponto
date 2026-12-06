"""Calendário do Paraguai: feriados nacionais da Lei 7.544/2025 e datas comemorativas.

Feriados (art. 1º): 1º/1, 1º/3, Quinta e Sexta-feira Santa, 1º/5, 14 e 15/5, 12/6, 20/6, 15/8, 29/9,
8/12 e 25/12, além dos domingos.

Móveis (art. 2º e 3º): 1º/3, 12/6, 20/6 e 29/9. O Poder Executivo pode, por decreto e a cada ano,
passá-los para a segunda-feira anterior ou seguinte. Como depende do decreto do ano, a lista traz a
data da lei; o gestor ajusta a data trasladada no calendário da empresa (e cadastra lá os até três
feriados extras que o Executivo pode decretar por ano, art. 4º).

Asueto (art. 7º) não é feriado: é dia útil, só para a administração pública. Não entra na lista.

Fonte: Lei nº 7.544/2025 (Biblioteca e Arquivo do Congresso, bacn.gov.py)."""
from datetime import date, timedelta

from ...apuracao import pascoa

FIXOS = [(1, 1, "Año Nuevo"), (3, 1, "Día de los Héroes"), (5, 1, "Día de los Trabajadores"),
         (5, 14, "Independencia Nacional"), (5, 15, "Independencia Nacional"),
         (6, 12, "Paz del Chaco"), (6, 20, "Jura de la Constitución Nacional"),
         (8, 15, "Fundación de Asunción"), (9, 29, "Victoria de Boquerón"),
         (12, 8, "Virgen de Caacupé"), (12, 25, "Navidad")]
# Os que o Executivo pode trasladar para a segunda-feira (art. 2º da Lei 7.544/2025)
MOVEIS = {(3, 1), (6, 12), (6, 20), (9, 29)}


def feriados_nacionais(ano: int) -> list[tuple[date, str]]:
    p = pascoa(ano)
    lista = [(date(ano, m, d), nome) for m, d, nome in FIXOS]
    lista += [(p - timedelta(days=3), "Jueves Santo"), (p - timedelta(days=2), "Viernes Santo")]
    return sorted(lista)


def movel(d: date) -> bool:
    """O feriado da lei nesta data pode ser trasladado por decreto?"""
    return (d.month, d.day) in MOVEIS


def facultativos(ano: int) -> list[tuple[date, str]]:
    """Sem ponto facultativo nacional para o setor privado."""
    return []


def _n_domingo(ano: int, mes: int, n: int) -> date:
    d = date(ano, mes, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def comemorativas(ano: int) -> list[tuple[date, str]]:
    """Datas que costumam mexer com o movimento (varejo, bares e restaurantes)."""
    fixas = [(2, 14, "San Valentín"), (5, 15, "Día de la Madre"), (6, 24, "San Juan"),
             (7, 30, "Día de la Amistad"), (8, 16, "Día del Niño"),
             (12, 24, "Nochebuena"), (12, 31, "Fin de Año")]
    lista = [(date(ano, m, d), nome) for m, d, nome in fixas]
    lista.append((_n_domingo(ano, 6, 2), "Día del Padre"))
    return sorted(lista)
