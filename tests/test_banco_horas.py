"""Relatório do banco de horas: saldo, evolução, vencimento (CLT art. 59) e Excel.
Rodar da raiz: python tests/test_banco_horas.py"""
import io
import os
import re
import sys
import tempfile
import types
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("ANTHROPIC_API_KEY", "ADMIN_EMAIL"):
    os.environ.pop(k, None)
sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=lambda **kw: None)

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import banco_horas  # noqa: E402
from app.db import Empresa, Fechamento, FechamentoLinha, SessionLocal, Usuario  # noqa: E402
from app.main import app  # noqa: E402


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def p(inicio, credito=0, debito=0, anterior=0):
    return {"inicio": inicio, "credito": credito, "debito": debito, "saldo_anterior": anterior}


def logica():
    assert banco_horas.mais_meses(date(2026, 8, 31), 6) == date(2027, 2, 28)
    assert banco_horas.mais_meses(date(2026, 1, 15), 12) == date(2027, 1, 15)
    hist = [p(date(2026, 1, 1), credito=600), p(date(2026, 3, 1), debito=120), p(date(2026, 6, 1), credito=60)]
    # o débito gasta as horas mais antigas: sobram 480 de janeiro (vencem 01/07) e 60 de junho (01/12)
    r = banco_horas.lotes(hist, 6, date(2026, 7, 15))
    assert r == {"vencido": 480, "breve": 0, "proximo": date(2026, 12, 1)}, r
    r = banco_horas.lotes(hist, 6, date(2026, 6, 10))
    assert r == {"vencido": 0, "breve": 480, "proximo": date(2026, 7, 1)}, r
    # acordo coletivo (12 meses): nada vencido em julho
    assert banco_horas.lotes(hist, 12, date(2026, 7, 15))["vencido"] == 0
    # saldo negativo trazido: o crédito primeiro paga a dívida
    r = banco_horas.lotes([p(date(2026, 1, 1), credito=150, anterior=-100)], 6, date(2026, 8, 1))
    assert r["vencido"] == 50, r
    # débito maior que o guardado: nada a vencer
    assert banco_horas.lotes([p(date(2026, 1, 1), credito=60, debito=200)], 6, date(2026, 9, 1))["vencido"] == 0


def main():
    logica()
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Padaria Sol", "nome": "Gil",
                              "email": "gil@sol.com", "senha": "segredo1"})
    g.post("/painel/equipe", data={"csrf": csrf(g, "/painel/equipe"), "nome": "Ana Souza", "celular": "98999990001"})
    hoje = date.today()
    mes_passado_fim = hoje.replace(day=1) - timedelta(days=1)
    with SessionLocal() as db:
        e = db.scalar(select(Empresa).where(Empresa.nome == "Padaria Sol"))
        assert e.controle == "banco" and e.banco_meses == 6
        ana = db.scalar(select(Usuario).where(Usuario.nome == "Ana Souza"))
        f1 = Fechamento(empresa_id=e.id, inicio=hoje - timedelta(days=240), fim=hoje - timedelta(days=210),
                        criado_por="Gil")
        f2 = Fechamento(empresa_id=e.id, inicio=mes_passado_fim.replace(day=1), fim=mes_passado_fim, criado_por="Gil")
        db.add_all([f1, f2])
        db.flush()
        db.add_all([
            FechamentoLinha(fechamento_id=f1.id, empresa_id=e.id, usuario_id=ana.id, extra_normal=300,
                            saldo_anterior=0, saldo_final=300),
            FechamentoLinha(fechamento_id=f2.id, empresa_id=e.id, usuario_id=ana.id, debito=60,
                            saldo_anterior=300, saldo_final=240)])
        db.commit()
        eid = e.id

    t = g.get("/painel/fechamento/banco-horas")
    assert t.status_code == 200, t.status_code
    tela = t.text
    assert "Ana Souza" in tela and "Vencido" in tela and "passaram do prazo de compensação" in tela
    assert "+4h00" in tela or "4h00" in tela, re.findall(r"[+−-]?\d+h\d\d", tela)[:10]
    # link no fechamento e no menu
    assert "/painel/fechamento/banco-horas" in g.get("/painel/fechamento").text

    x = g.get("/painel/fechamento/banco-horas.xlsx")
    assert x.status_code == 200 and "spreadsheetml" in x.headers["content-type"]
    wb = load_workbook(io.BytesIO(x.content))
    ws = wb["Saldo"]
    cab = [c.value for c in ws[1]]
    linha = [c.value for c in ws[2]]
    assert linha[0] == "Ana Souza"
    assert linha[cab.index("Saldo atual (em aberto)")] == 4.0
    assert linha[cab.index("Vencido (pagar como extra)")] == 4.0
    assert [c.value for c in wb["Histórico"][1]][0] == "Funcionário"

    # acordo coletivo: 12 meses, nada vencido
    with SessionLocal() as db:
        db.get(Empresa, eid).banco_meses = 12
        db.commit()
    assert "passaram do prazo de compensação" not in g.get("/painel/fechamento/banco-horas").text

    # controle por hora extra: não há banco
    with SessionLocal() as db:
        db.get(Empresa, eid).controle = "extra"
        db.commit()
    tela = g.get("/painel/fechamento/banco-horas").text
    assert "não existe banco de horas" in tela
    assert g.get("/painel/fechamento/banco-horas.xlsx").status_code in (302, 303, 307)
    print("ok: relatório do banco de horas")


if __name__ == "__main__":
    main()
