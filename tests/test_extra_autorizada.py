"""Hora extra só com autorização (Brasil): o app avisa no fim da jornada, o gestor autoriza ou pede para
encerrar, e a extra sem autorização é conferida em Problemas de ponto (paga ou tempo particular,
CLT art. 4º, §2º, com motivo). A marcação nunca muda. Rodar da raiz:
.venv/Scripts/python tests/test_extra_autorizada.py"""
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
from app.db import Batida, Empresa, ExtraDecisao, SessionLocal, Usuario  # noqa: E402
from app.main import app  # noqa: E402

DOM = date(2026, 11, 15)
SEG, TER = DOM + timedelta(days=1), DOM + timedelta(days=2)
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


def main():
    as_("07:00", DOM)
    g = novo()
    posta(g, "/cadastro", csrf(g, "/cadastro"), aceito="1", empresa="Bistrô", nome="Gil", email="gil@b.com", senha="segredo1")
    tg = csrf(g, "/painel/config")
    posta(g, "/painel/config", tg, nome="Bistrô", lat=str(LAT), lng=str(LNG), raio_m="150",
          tolerancia_min="10", fuso="America/Sao_Paulo", bloquear_fora="1", ajuste_dias="7",
          fotos_dias="45", estado="CE", semana_inicio="6", frequencia="weekly",
          periodo_ancora=DOM.isoformat(), intervalo_padrao_min="30",
          tolerancia_dia_min="7", pct_noturno="0", pct_feriado="0")
    posta(g, "/painel/equipe", tg, nome="Ana Souza", celular="85999990001")
    with SessionLocal() as db:
        assert db.scalar(select(Empresa.pais)) in (None, "", "BR")
        ana_id = db.scalar(select(Usuario.id).where(Usuario.nome == "Ana Souza"))
        token = db.get(Usuario, ana_id).convite_token
    ana = novo()
    posta(ana, f"/convite/{token}", csrf(ana, f"/convite/{token}"), senha="senha123", consentimento="1")
    ta = csrf(ana, "/app")
    posta(g, "/painel/escala/turno", tg, usuario_id=ana_id, data=SEG.isoformat(), modo="trabalho",
          inicio="09:00", fim="13:00", intervalo="0", repetir="uteis")

    # ---- regra desligada: nada muda
    assert "Em hora extra agora" not in g.get("/painel/ponto/problemas").text
    posta(g, "/painel/config/regras-ponto", tg, entrada_antecipada_min="0", saida_auto_min="0",
          aviso_extra_min="30", intervalo_antecipado_min="0", extra_so_autorizada="1")
    with SessionLocal() as db:
        assert db.scalar(select(Empresa.extra_so_autorizada)) is True

    # ---- segunda: passa da jornada sem autorização
    as_("09:00", SEG)
    bater(ana, ta)
    as_("12:00", SEG)
    assert 'id="fim-jornada"' not in ana.get("/app").text
    as_("13:30", SEG)
    assert "Sua jornada de hoje terminou" in ana.get("/app").text
    with SessionLocal() as db:
        novos = extra.verificar(db)
        assert any(a.tipo == "hora_extra" and "sem hora extra autorizada" in a.texto for a in novos)
    tela = g.get("/painel/ponto/problemas").text
    assert "Em hora extra agora" in tela and "Ana Souza" in tela and "Sem autorização" in tela
    tp = csrf(g, "/painel/ponto/problemas")
    posta(g, "/painel/ponto/extra/encerrar", tp, usuario_id=str(ana_id))
    assert "recebeu o pedido para bater a saída" in flash(g, "/painel/ponto/problemas")
    as_("14:00", SEG)
    assert bater(ana, ta)["tipo"] == "saida"

    r, d = apurado(ana_id, SEG)
    assert d["extra"] == 60 and d["extra_pendente"] and r["extra_sem_autorizacao"] == 1, (d["extra"], r)
    assert "Extra sem autorização" in d["marcas"]
    tela = g.get("/painel/ponto/problemas").text
    chave = f"x-{ana_id}-{SEG.isoformat()}"
    assert "Hora extra sem autorização" in tela and f'name="hora_{chave}"' in tela and 'value="01:00"' in tela

    # ---- pagar menos sem motivo é recusado; com motivo, o resto vira tempo particular
    tp = csrf(g, "/painel/ponto/problemas")
    g.post("/painel/ponto/problemas", data={"csrf": tp, f"sel_{chave}": "1", f"hora_{chave}": "00:30"})
    with SessionLocal() as db:
        assert not db.scalar(select(ExtraDecisao.id))
    g.post("/painel/ponto/problemas", data={"csrf": tp, f"sel_{chave}": "1", f"hora_{chave}": "02:00",
                                           f"motivo_{chave}": "x"})
    with SessionLocal() as db:
        assert not db.scalar(select(ExtraDecisao.id))
    g.post("/painel/ponto/problemas", data={"csrf": tp, f"sel_{chave}": "1", f"hora_{chave}": "00:30",
                                           f"motivo_{chave}": "Ficou conversando depois do expediente"})
    with SessionLocal() as db:
        dec = db.scalar(select(ExtraDecisao))
        assert dec.situacao == "particular" and dec.pagar_min == 30 and dec.por == "Gil"
        assert db.scalar(select(func.count(Batida.id)).where(Batida.usuario_id == ana_id)) == 2  # marcação intacta
    r, d = apurado(ana_id, SEG)
    assert d["extra"] == 30 and d["particular"] == 30 and not d["extra_pendente"]
    assert r["extra_normal"] == 30 and r["particular"] == 30 and r["extra_sem_autorizacao"] == 0
    assert any("tempo particular: 0h30" in o and "conversando" in o for o in d["obs"])
    assert chave not in g.get("/painel/ponto/problemas").text

    # ---- terça: autorizada com antecedência; o app mostra e a extra conta inteira, sem pendência
    tp = csrf(g, "/painel/ponto/problemas")
    posta(g, "/painel/ponto/extra/autorizar", tp, usuario_id=str(ana_id), data=TER.isoformat())
    assert "autorizada para" in flash(g, "/painel/ponto/problemas")
    as_("09:00", TER)
    bater(ana, ta)
    as_("13:30", TER)
    assert "Hora extra autorizada pelo gestor hoje." in ana.get("/app").text
    assert "Autorizada por Gil" in g.get("/painel/ponto/problemas").text
    as_("14:00", TER)
    bater(ana, ta)
    r, d = apurado(ana_id, TER)
    assert d["extra"] == 60 and not d["extra_pendente"] and r["extra_normal"] == 60
    assert f"x-{ana_id}-{TER.isoformat()}" not in g.get("/painel/ponto/problemas").text

    # ---- data no passado é recusada
    posta(g, "/painel/ponto/extra/autorizar", tp, usuario_id=str(ana_id), data=DOM.isoformat())
    assert "Escolha o funcionário" in flash(g, "/painel/ponto/problemas")
    print("OK: hora extra só com autorização passou")


if __name__ == "__main__":
    main()
