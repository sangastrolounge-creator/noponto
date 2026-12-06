"""Descanso entre jornadas no Paraguai: ainda sem regra (Fase 2 do plano do Paraguai).

As funções existem para a tela da escala funcionar igual; nenhuma marca turno nem calcula prêmio."""
from datetime import date

from ...escala_justa import _valor, antes_de_mudar  # noqa: F401  (só leem os turnos)


def regra(e):
    return None


def situacao_semana(db, e, seg: date):
    return None


def avaliar_mudancas(db, e, uid: int, dias: list, antes: dict, autor: str, a_pedido: bool = False) -> list:
    return []


def premios_por_dia(db, e, ini: date, fim: date) -> dict:
    return {}


def descansos_curtos_na_grade(e, turnos: dict, equipe, dias: list) -> set:
    return set()


def curtos_ao_salvar(db, uid: int, dias: list) -> list:
    return []
