"""Janela de horário de cada marcação da escala: a batida é entrada, saída para o intervalo, volta ou saída
conforme o horário (com X min antes e depois), seguindo a ordem; a saída do fim do turno não tem limite
para frente; a entrada do turno seguinte não vira saída de um turno esquecido aberto. 0 = só a ordem.
Rodar da raiz: .venv/Scripts/python tests/test_janela_ponto.py"""
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("PUBLIC_URL", "ADMIN_EMAIL"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import db as banco  # noqa: E402
from app import apuracao, extra, regras  # noqa: E402
from app.db import Alerta, Batida, Empresa, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402

DOM = date(2026, 11, 15)
SEG, TER, QUA, QUI = (DOM + timedelta(days=i) for i in (1, 2, 3, 4))
relogio = {"agora": None}
banco.agora = lambda: relogio["agora"]
LAT, LNG = 25.77, -80.19


def as_(hora, d):
    h, m = hora.split(":")
    relogio["agora"] = datetime(d.year, d.month, d.day, int(h), int(m)) + timedelta(hours=3)


def novo():
    return TestClient(app, follow_redirects=False)


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def posta(cli, caminho, token, **dados):
    return cli.post(caminho, data={"csrf": token, **dados})


def flash(cli, caminho):
    m = re.search(r'class="aviso[^"]*">([^<]+)<', cli.get(caminho).text)
    return m.group(1) if m else ""


def saidas(uid):
    with SessionLocal() as db:
        return [(regras.para_local(db.get(Usuario, uid).empresa, b.momento).strftime("%m/%d %H:%M"),
                 b.origem, b.conferida, b.anulada)
                for b in db.scalars(select(Batida).where(Batida.usuario_id == uid, Batida.tipo == "saida")
                                    .order_by(Batida.id))]


def bater(cli, tk):
    r = cli.post("/app/ponto", json={"lat": LAT, "lng": LNG, "precisao": 10}, headers={"X-CSRF": tk})
    assert r.status_code == 200, r.text
    return r.json()


def apurado(uid, dia):
    with SessionLocal() as db:
        e = db.get(Usuario, uid).empresa
        r = apuracao.apurar(db, e, dia, dia, uid, semana=False)[0]
        return r, r["dias"][0]


def tipos(uid, dia):
    with SessionLocal() as db:
        e = db.get(Usuario, uid).empresa
        return [(b.tipo, regras.para_local(e, b.momento).strftime("%H:%M")) for b in db.scalars(
            select(Batida).where(Batida.usuario_id == uid, Batida.dia == dia, regras.VALIDA).order_by(Batida.momento))]


def main():
    as_("07:00", DOM)
    g = novo()
    posta(g, "/cadastro", csrf(g, "/cadastro"), aceito="1", empresa="Bistrô", nome="Gil", email="gil@b.com", senha="segredo1")
    tg = csrf(g, "/painel/config")
    posta(g, "/painel/config", tg, nome="Bistrô", lat=str(LAT), lng=str(LNG), raio_m="150",
          tolerancia_min="10", fuso="America/Sao_Paulo", bloquear_fora="1", ajuste_dias="7",
          fotos_dias="45", estado="CE", semana_inicio="6", frequencia="weekly",
          periodo_ancora=DOM.isoformat(), intervalo_padrao_min="60", tolerancia_dia_min="7",
          pct_noturno="0", pct_feriado="0")
    posta(g, "/painel/equipe", tg, nome="Ana Souza", celular="85999990001")
    with SessionLocal() as db:
        assert db.scalar(select(Empresa.janela_ponto_min)) == 60      # vem ligada com 60 min
        ana_id = db.scalar(select(Usuario.id).where(Usuario.nome == "Ana Souza"))
        token = db.get(Usuario, ana_id).convite_token
        for d in (SEG, TER, QUA):   # 15:00-23:00, intervalo das 17:00 às 18:00
            db.add(Turno(empresa_id=db.get(Usuario, ana_id).empresa_id, usuario_id=ana_id, data=d,
                         inicio="15:00", fim="23:00", intervalo_min=60, intervalo_inicio="17:00"))
        db.add(Turno(empresa_id=db.get(Usuario, ana_id).empresa_id, usuario_id=ana_id, data=QUI,
                     inicio="09:00", fim="13:00"))
        db.commit()
    ana = novo()
    posta(ana, f"/convite/{token}", csrf(ana, f"/convite/{token}"), senha="senha123", consentimento="1")
    ta = csrf(ana, "/app")

    # ---- segunda: esqueceu a entrada; às 16:10 (passou de 15:00 + 60) já é a saída para o intervalo
    as_("16:10", SEG)
    t = ana.get("/app").text
    assert 'id="bater"' in t and "Bater saída" in t, t[-3000:]     # o botão já mostra que será saída
    assert bater(ana, ta)["tipo"] == "saida"
    as_("17:30", SEG)     # a saída do intervalo já foi ocupada pela batida das 16:10: esta é a volta
    assert bater(ana, ta)["tipo"] == "entrada"
    as_("23:10", SEG)
    assert bater(ana, ta)["tipo"] == "saida"
    assert tipos(ana_id, SEG) == [("saida", "16:10"), ("entrada", "17:30"), ("saida", "23:10")]
    r, d = apurado(ana_id, SEG)
    assert "Batida incompleta" in d["marcas"]          # a entrada que faltou fica para o gestor corrigir

    # ---- terça: dia normal; a saída do fim vale para frente (hora extra); a do intervalo não é "saída antecipada"
    for hora, tipo in (("14:58", "entrada"), ("17:02", "saida"), ("18:01", "entrada"), ("23:40", "saida")):
        as_(hora, TER)
        assert bater(ana, ta)["tipo"] == tipo, hora
    with SessionLocal() as db:
        assert not db.scalar(select(Alerta.id).where(Alerta.tipo == "saida_antecipada",
                                                     Alerta.texto.contains("17:02") | Alerta.texto.contains("saiu 5h")))

    # ---- quarta: esqueceu a saída para o intervalo; a batida das 18:20 é a volta (entrada), não a saída
    as_("15:00", QUA)
    bater(ana, ta)
    as_("18:20", QUA)
    assert bater(ana, ta)["tipo"] == "entrada"
    # e esqueceu a saída do fim: o ponto fica aberto
    # ---- quinta 09:05 (menos de 18 h depois): é a entrada do turno de quinta, não a saída de quarta
    as_("09:00", QUI)
    t = ana.get("/app").text
    assert "Bater saída" not in t, "o botão deve mostrar entrada"
    as_("09:05", QUI)
    assert bater(ana, ta)["tipo"] == "entrada"
    assert tipos(ana_id, QUI) == [("entrada", "09:05")]
    assert tipos(ana_id, QUA) == [("entrada", "15:00"), ("entrada", "18:20")]

    # ---- janela 0: volta a valer só a ordem (aberta = saída)
    posta(g, "/painel/config/regras-ponto", tg, entrada_antecipada_min="0", saida_auto_min="0",
          aviso_extra_min="30", intervalo_antecipado_min="0", janela_ponto_min="0")
    with SessionLocal() as db:
        assert db.scalar(select(Empresa.janela_ponto_min)) == 0
    as_("09:30", QUI)
    assert bater(ana, ta)["tipo"] == "saida"
    print("OK: janela de horário das marcações passou")


if __name__ == "__main__":
    main()
