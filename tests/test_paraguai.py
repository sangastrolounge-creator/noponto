"""Paraguai, fase 3: apuração pelo Código do Trabalho (jornada diurna, noturna e mista pelas
marcações, limites por dia e semana, extra de 50% e de 100% em feriado, extra recorrente).
Rodar da raiz: python tests/test_paraguai.py"""
import io
import os
import sys
import tempfile
import types
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("ANTHROPIC_API_KEY", "ADMIN_EMAIL"):
    os.environ.pop(k, None)
sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=lambda **kw: None)

from sqlalchemy import select  # noqa: E402

from app import paises, regras  # noqa: E402
from app.db import (Ausencia, Batida, Empresa, Feriado, FechamentoLinha, SessionLocal, Turno, Usuario,  # noqa: E402
                    criar_tabelas)
from app.paises.py import apuracao as ap  # noqa: E402
from app.paises.py import ferias as fe  # noqa: E402

SEG = date(2027, 1, 4)


def puras():
    assert ap.tipo_jornada(480, 0) == "diurna" and ap.tipo_jornada(420, 420) == "noturna"
    assert ap.tipo_jornada(480, 120) == "mista" and ap.tipo_jornada(0, 0) == ""
    assert ap.dividir_dia("diurna", 540, 0, 2880) == (480, 60)
    assert ap.dividir_dia("mista", 480, 0, 2700) == (450, 30)
    assert ap.dividir_dia("noturna", 480, 0, 2520) == (420, 60)
    assert ap.dividir_dia("diurna", 480, 2700, 2880) == (180, 300)     # passa do limite da semana
    e = Empresa(fuso="America/Asuncion")
    utc = lambda d, h, m=0: regras.para_utc(e, datetime(d.year, d.month, d.day, h, m))  # noqa: E731
    assert ap.minutos_noturnos(e, utc(SEG, 14), utc(SEG, 22)) == 120
    assert ap.minutos_noturnos(e, utc(SEG, 22), utc(SEG + timedelta(days=1), 6)) == 480
    assert ap.minutos_noturnos(e, utc(SEG, 5), utc(SEG, 13)) == 60


def ferias_e_aguinaldo():
    assert [fe.dias_de_direito(a) for a in (0, 1, 5, 6, 10, 11, 25)] == [0, 12, 12, 18, 18, 30, 30]
    adm = date(2020, 3, 10)
    per = fe.periodos(adm, date(2026, 12, 6))
    assert [p["anos"] for p in per] == [1, 2, 3, 4, 5, 6] and per[-1]["dias"] == 18
    assert per[0]["completou"] == date(2021, 3, 10) and per[0]["prazo"] == date(2022, 3, 31)
    assert fe.aniversario(date(2024, 2, 29), 1) == date(2025, 2, 28)
    # 12 + 12 + 12 + 12 + 12 + 18 = 78 dias; tirou 58: falta o fim do 5º e todo o 6º
    s = fe.saldo(adm, date(2027, 2, 15), 58)
    assert [p["falta"] for p in s] == [0, 0, 0, 0, 2, 18]
    assert s[4]["situacao"] == "vencido"          # 5º ano: prazo 31/03/2026
    assert s[5]["situacao"] == "vence"            # 6º ano: prazo 31/03/2027, menos de 60 dias
    assert fe.saldo(adm, date(2026, 12, 6), 78)[-1]["situacao"] == ""
    # dias úteis: domingo e feriado não contam (segunda 04/01/2027 a domingo 10/01/2027, um feriado)
    assert fe.dias_uteis(date(2027, 1, 4), date(2027, 1, 10), {date(2027, 1, 6)}) == 5
    # aguinaldo: ano cheio = 1 salário; admitido em 01/07 = meio salário; saiu em 31/03 = 3 meses
    assert fe.aguinaldo(300000000, date(2020, 1, 1), None, 2026) == 300000000
    assert fe.aguinaldo(300000000, date(2026, 7, 1), None, 2026) == round(300000000 * (5 + 31 / 30) / 12)
    assert fe.aguinaldo(120000, date(2020, 1, 1), date(2026, 3, 31), 2026) == round(120000 * (2 + 31 / 30) / 12)
    assert fe.aguinaldo(120000, date(2027, 1, 1), None, 2026) == 0


def csrf(cli, caminho):
    import re
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def telas():
    """Fase 6: empresa de teste, página do mês, motivo da extra, guarani, espanhol e cédula."""
    from fastapi.testclient import TestClient
    from app.core import dinheiro, gerar_hash
    from app.db import MotivoExtra
    from app.main import app
    from app.paises.py import telas as pt
    assert dinheiro(300000000, "PY") == "₲ 3.000.000" and dinheiro(150, "PY") == "₲ 2"
    with SessionLocal() as db:
        e = pt.criar_teste(db)
        db.commit()
        eid = e.id
        assert pt.empresa_teste_id(db) == eid and e.pais == "PY"
        g = db.scalar(select(Usuario).where(Usuario.empresa_id == eid, Usuario.papel == "gestor"))
        g.senha_hash = gerar_hash("segredo1")
        ana = db.scalar(select(Usuario).where(Usuario.empresa_id == eid, Usuario.nome == "Ana Benítez"))
        hoje = regras.hoje(e)
        ini = regras.para_utc(e, datetime(hoje.year, hoje.month, 1, 7))
        db.add(Batida(empresa_id=eid, usuario_id=ana.id, tipo="entrada", momento=ini, dia=hoje.replace(day=1)))
        db.add(Batida(empresa_id=eid, usuario_id=ana.id, tipo="saida", momento=ini + timedelta(hours=10),
                      dia=hoje.replace(day=1)))
        db.commit()
        email, ana_id, dia1 = g.email, ana.id, hoje.replace(day=1)
    c = TestClient(app, follow_redirects=False)
    r = c.post("/entrar", data={"csrf": csrf(c, "/entrar"), "login": email, "senha": "segredo1"})
    assert r.status_code == 303, r.text[:300]
    t = c.get("/painel/paraguai").text
    assert "REOP" in t and "Ana Benítez" in t and "/painel/reop.xlsx?mes=" in t
    assert "Horas extras del mes" in t                       # empresa do Paraguai abre em espanhol
    assert "₲" in t
    tk = csrf(c, "/painel/paraguai")
    c.post("/painel/paraguai/motivo", data={"csrf": tk, "usuario_id": ana_id, "dia": dia1.isoformat(),
                                            "texto": "Inventario de fin de mes", "mes": f"{dia1:%Y-%m}"})
    with SessionLocal() as db:
        assert db.scalar(select(MotivoExtra.texto).where(MotivoExtra.usuario_id == ana_id)) == "Inventario de fin de mes"
    r = c.get(f"/painel/reop.xlsx?mes={dia1:%Y-%m}")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    from openpyxl import load_workbook
    horas = {row[0]: row for row in load_workbook(io.BytesIO(r.content))["Horas del mes"].iter_rows(min_row=3, values_only=True)}
    assert "Inventario de fin de mes" in horas["Ana Benítez"][10]
    assert c.get("/painel/fechamento").status_code == 200    # a tela comum do fechamento abre para o Paraguai
    assert c.get("/painel/equipe/novo").status_code == 200
    # empresa do Brasil não vê as telas do Paraguai
    b = TestClient(app, follow_redirects=False)
    b.post("/cadastro", data={"csrf": csrf(b, "/cadastro"), "aceito": "1", "empresa": "Bar Brasil",
                              "nome": "Gestor BR", "email": "gestor@barbrasil.com", "senha": "segredo1"})
    assert b.get("/painel/paraguai").status_code == 404 and b.get("/painel/reop.xlsx").status_code == 404


def main():
    puras()
    ferias_e_aguinaldo()
    criar_tabelas()
    regras.hoje = lambda e=None: date(2027, 2, 1)
    regras.agora_local = lambda e=None: datetime(2027, 2, 1, 12, 0)
    with SessionLocal() as db:
        e = Empresa(nome="Bodega Asunción", pais="PY", fuso="America/Asuncion", tolerancia_dia_min=5)
        db.add(e)
        db.flush()
        assert paises.regras_de(e).CODIGO == "PY"
        pessoas = {}
        for nome in ("Ana", "Bruno", "Carla"):
            u = Usuario(empresa_id=e.id, nome=nome, papel="funcionario", na_escala=True)
            db.add(u)
            db.flush()
            pessoas[nome] = u

        def turno(nome, d, h_ini, horas):
            ini = regras.para_utc(e, datetime(d.year, d.month, d.day, h_ini))
            db.add(Batida(empresa_id=e.id, usuario_id=pessoas[nome].id, tipo="entrada", momento=ini, dia=d))
            db.add(Batida(empresa_id=e.id, usuario_id=pessoas[nome].id, tipo="saida",
                          momento=ini + timedelta(hours=horas), dia=d))

        # Ana: diurna de 9 h, mista de 8 h (14h–22h), noturna de 8 h (22h–6h) e 4 h num feriado
        turno("Ana", SEG, 8, 9)
        turno("Ana", SEG + timedelta(days=1), 14, 8)
        turno("Ana", SEG + timedelta(days=2), 22, 8)
        db.add(Feriado(empresa_id=e.id, data=SEG + timedelta(days=3), nome="Feriado de teste"))
        turno("Ana", SEG + timedelta(days=3), 8, 4)
        # Bruno, na semana seguinte (sem feriado): 8 h diurnas de segunda a sábado (48 h, no limite)
        # e mais 4 h no domingo
        SEG2 = SEG + timedelta(weeks=1)
        for i in range(6):
            turno("Bruno", SEG2 + timedelta(days=i), 7, 8)
        turno("Bruno", SEG2 + timedelta(days=6), 7, 4)
        # Carla: 9 h numa segunda de cada uma de três semanas
        for i in range(3):
            turno("Carla", SEG + timedelta(weeks=i), 7, 9)
        db.commit()

        r = {x["u"].nome: x for x in paises.regras_de(e).apurar(db, e, SEG, SEG + timedelta(days=6))}
        ana = r["Ana"]
        dias = {x["dia"]: x for x in ana["dias"]}
        assert [dias[SEG + timedelta(days=i)]["tipo"] for i in range(3)] == ["diurna", "mista", "noturna"]
        assert (dias[SEG]["regular"], dias[SEG]["extra"]) == (480, 60)
        assert (dias[SEG + timedelta(days=1)]["regular"], dias[SEG + timedelta(days=1)]["extra"]) == (450, 30)
        assert dias[SEG + timedelta(days=1)]["noturno"] == 120
        assert (dias[SEG + timedelta(days=2)]["regular"], dias[SEG + timedelta(days=2)]["extra"]) == (420, 60)
        assert dias[SEG + timedelta(days=3)]["extra_especial"] == 240 and dias[SEG + timedelta(days=3)]["regular"] == 0
        assert (ana["extra_normal"], ana["extra_especial"], ana["feriado_min"]) == (150, 240, 240)
        assert ana["trabalhado"] == 9 * 60 + 8 * 60 + 8 * 60 + 4 * 60 and ana["noturno"] == 600
        bruno = {x["u"].nome: x for x in paises.regras_de(e).apurar(db, e, SEG2, SEG2 + timedelta(days=6))}["Bruno"]
        assert (bruno["regular"], bruno["extra_normal"]) == (48 * 60, 240), (bruno["regular"], bruno["extra_normal"])
        assert not bruno["extra_recorrente"]

        # o mês: Carla fez extra em 3 semanas
        mes = {x["u"].nome: x for x in paises.regras_de(e).apurar(db, e, date(2027, 1, 1), date(2027, 1, 31))}
        assert mes["Carla"]["semanas_com_extra"] == 3 and mes["Carla"]["extra_recorrente"]
        assert mes["Carla"]["extra_normal"] == 180

        # fechamento grava as linhas
        f = paises.regras_de(e).fechar(db, e, SEG, SEG + timedelta(days=6), "Gestor")
        db.commit()
        linhas = {ln.usuario_id: ln for ln in db.query(FechamentoLinha).filter_by(fechamento_id=f.id)}
        la = linhas[pessoas["Ana"].id]
        assert (la.extra_normal, la.extra_especial, la.noturno, la.regular) == (150, 240, 600, 480 + 450 + 420)
        # situação de férias da empresa: Ana com 6 anos de casa e 10 dias tirados em janeiro
        ana_u = pessoas["Ana"]
        ana_u.data_admissao, ana_u.salario_centavos = date(2020, 3, 10), 300000000
        db.add(Ausencia(empresa_id=e.id, usuario_id=ana_u.id, tipo="ferias", inicio=date(2027, 1, 11),
                        fim=date(2027, 1, 21), situacao="aprovado"))
        db.commit()
        sit = {x["u"].nome: x for x in paises.regras_de(e).ferias.situacao(db, e, date(2027, 2, 1))}
        assert set(sit) == {"Ana"}                       # só quem tem data de admissão
        assert sit["Ana"]["falta"] == 78 - 10 and sit["Ana"]["alerta"]
        assert sit["Ana"]["aguinaldo"] == round(300000000 * (1 + 1 / 30) / 12)   # até 1º de fevereiro
        # planilha do mês para o REOP e o contador
        from openpyxl import load_workbook
        from app.paises.py import reop
        assert reop.mes_de("2027-01", date(2027, 2, 1)) == (date(2027, 1, 1), date(2027, 1, 31))
        assert reop.mes_de("lixo", date(2027, 3, 5)) == (date(2027, 2, 1), date(2027, 2, 28))
        db.add(Turno(empresa_id=e.id, usuario_id=ana_u.id, data=SEG, inicio="08:00", fim="16:00"))
        db.commit()
        linhas = {x["u"].nome: x for x in reop.dados(db, e, date(2027, 1, 1), date(2027, 1, 31))}
        assert linhas["Ana"]["salario"] == 3000000 and linhas["Ana"]["ferias_mes"] == 10
        assert linhas["Ana"]["ferias_pendentes"] == 68 and linhas["Ana"]["horario"] == "08:00–16:00"
        wb = load_workbook(io.BytesIO(reop.planilha(db, e, date(2027, 1, 1), date(2027, 1, 31))))
        assert wb.sheetnames == ["Libro REOP", "Control de jornada", "Horas del mes"]
        lib = {row[0]: row for row in wb["Libro REOP"].iter_rows(min_row=3, values_only=True)}
        assert lib["Ana"][3] == "10/03/2020" and lib["Ana"][4] == 3000000 and lib["Ana"][8] == 68
        horas = {row[0]: row for row in wb["Horas del mes"].iter_rows(min_row=3, values_only=True)}
        assert horas["Carla"][3] == "3:00" and horas["Carla"][9] == "sí"
    telas()
    print("ok: apuração do Paraguai")


if __name__ == "__main__":
    main()
