"""Escala: repetição "uma vez por mês" (a mesma semana do mês, no mesmo dia da semana), por cima da escala
fixa semanal. Rodar da raiz: python tests/test_escala_mensal.py"""
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "SEM_AGENDADOR": "1", "IDIOMA_PADRAO": "pt"})
for k in ("PUBLIC_URL", "ADMIN_EMAIL", "ASAAS_API_KEY"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import db as banco  # noqa: E402
from app import regras  # noqa: E402
from app.db import EscalaMensal, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402

relogio = {"agora": datetime(2026, 11, 2, 10, 0)}       # segunda 02/11/2026, 07:00 em Brasília
banco.agora = lambda: relogio["agora"]


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def turno(uid, d):
    with SessionLocal() as db:
        t = db.scalar(select(Turno).where(Turno.usuario_id == uid, Turno.data == d))
        return None if not t else ("folga" if t.folga else f"{t.inicio}-{t.fim}")


def main():
    # regras puras
    assert regras.semana_do_mes(date(2026, 11, 10)) == 2           # 2ª terça de novembro
    assert regras.semana_do_mes(date(2026, 12, 29)) == 5           # 5ª terça de dezembro = a última
    r = EscalaMensal(dia_semana=1, semana_mes=5)
    assert regras.bate_mensal(r, date(2026, 11, 24)) and not regras.bate_mensal(r, date(2026, 11, 17))
    assert regras.nome_mensal(1, 2) == "toda 2ª terça-feira do mês"
    assert regras.nome_mensal(5, 5) == "todo último sábado do mês"

    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bar A", "nome": "Gil",
                              "email": "gil@a.com", "senha": "segredo1"})
    tg = csrf(g, "/painel/config")
    g.post("/painel/config", data={"csrf": tg, "nome": "Bar A", "lat": "-2.53", "lng": "-44.30", "raio_m": "150",
                                   "tolerancia_min": "10", "fuso": "America/Sao_Paulo"})
    g.post("/painel/equipe", data={"csrf": tg, "nome": "Ana Souza", "celular": "98999990001"})
    with SessionLocal() as db:
        ana = db.scalar(select(Usuario.id).where(Usuario.nome == "Ana Souza"))

    def salvar(data, **extra):
        return g.post("/painel/escala/turno", data={"csrf": tg, "usuario_id": ana, "data": data, "modo": "trabalho",
                                                    "inicio": "08:00", "fim": "16:00", "intervalo": "60",
                                                    "repetir": "dia", **extra})

    # toda terça, toda semana: 08:00–16:00
    salvar("2026-11-03", repeticao="semana")
    # toda 2ª terça do mês: folga (por cima da semanal)
    r = salvar("2026-11-10", repeticao="mes", modo="folga", repetir="semana")   # "aplicar em" é ignorado
    assert r.status_code == 303
    g.get("/painel/escala?semana=2027-01-11")          # gera as semanas até janeiro
    for d in ("2026-11-09", "2026-11-17", "2026-12-01", "2026-12-07", "2027-01-05"):
        g.get(f"/painel/escala?semana={d}")
    assert turno(ana, date(2026, 11, 10)) == "folga"
    assert turno(ana, date(2026, 11, 11)) is None                    # "aplicar em" não espalhou
    assert turno(ana, date(2026, 11, 17)) == "08:00-16:00"           # 3ª terça: semanal
    assert turno(ana, date(2026, 12, 8)) == "folga"                  # 2ª terça de dezembro
    assert turno(ana, date(2026, 12, 1)) == "08:00-16:00"
    assert turno(ana, date(2027, 1, 12)) == "folga"                  # 2ª terça de janeiro
    with SessionLocal() as db:
        rs = list(db.scalars(select(EscalaMensal)))
        assert [(x.dia_semana, x.semana_mes, x.folga) for x in rs] == [(1, 2, True)]
    assert "toda 2ª terça-feira do mês" in g.get("/painel/historico").text

    # último sábado do mês: 10:00–14:00 (sem escala semanal nesse dia)
    g.post("/painel/escala/turno", data={"csrf": tg, "usuario_id": ana, "data": "2026-11-28", "modo": "trabalho",
                                         "inicio": "10:00", "fim": "14:00", "intervalo": "0", "repeticao": "mes"})
    for d in ("2026-12-21", "2026-12-28"):
        g.get(f"/painel/escala?semana={d}")
    assert turno(ana, date(2026, 11, 28)) == "10:00-14:00"
    assert turno(ana, date(2026, 12, 26)) == "10:00-14:00"           # último sábado de dezembro
    assert turno(ana, date(2026, 12, 19)) is None

    # "Limpar" com a repetição mensal tira a regra: a 2ª terça volta à escala da semana
    g.post("/painel/escala/turno", data={"csrf": tg, "usuario_id": ana, "data": "2026-12-08", "modo": "limpar",
                                         "repeticao": "mes"})
    g.get("/painel/escala?semana=2027-01-11")
    assert turno(ana, date(2027, 1, 12)) == "08:00-16:00"
    with SessionLocal() as db:
        assert [(x.dia_semana, x.semana_mes) for x in db.scalars(select(EscalaMensal))] == [(5, 5)]

    # a janela mostra a opção (o texto "toda Nª ..." é montado na tela pela data clicada)
    t = g.get("/painel/escala").text
    assert '<option value="mes" id="d-rep-mes">' in t and "regraMes" in t
    print("ok: escala uma vez por mês")


if __name__ == "__main__":
    main()
