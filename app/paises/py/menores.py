"""Trabalho de menores no Paraguai: ainda sem regra (Fase 2 do plano do Paraguai).

As regras do Código da Infância (Lei 1.680/2001) e do Código do Trabalho vão ser escritas depois
de conferidas com advogado paraguaio. Até lá a escala não marca nada, em vez de aplicar a CLT."""
from datetime import date


def regra(e, u, d: date):
    return None, ""


def problemas_do_turno(r, t, feriados=frozenset()) -> list[str]:
    return []


def feriados_de(db, e, ini: date, fim: date) -> set:
    return set()


def conferir_grade(db, e, equipe, turnos: dict, dias: list) -> dict:
    return {"dia": {}, "semana": {}, "menores": {}}


def problemas_ao_salvar(db, e, u, dias: list) -> list[str]:
    return []
