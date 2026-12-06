"""Salário mínimo no Paraguai: ainda sem tabela (valor a confirmar, ver o documento de requisitos).

Com a tabela vazia ninguém aparece como abaixo do mínimo; a tela não mostra o aviso."""
from datetime import date

ATUALIZADO_EM = None
NACIONAL: list = []
CIDADES: dict = {}


def cidades_do(estado: str = "") -> list:
    return []


def minimo(e, d: date, gorjeta: bool = False) -> dict:
    return {"centavos": 0, "fonte": "", "hora": 0}


def proxima_mudanca(e, d: date, dias: int = 60):
    return None


def abaixo(db, e, d: date) -> list[dict]:
    return []


def aviso(lista: list[dict]) -> str:
    return ""


def situacao(db, e, d: date) -> dict:
    n = minimo(e, d)
    return {"normal": n, "gorjeta": n, "proxima": None, "nacional": 0, "abaixo": [], "abaixo_depois": []}
