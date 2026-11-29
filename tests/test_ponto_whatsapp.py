"""Ponto pelo WhatsApp: "ponto" -> pedido de localização -> localização atual -> entrada/saída registrada.
Quem não é funcionário (ou empresa sem o recurso) segue para o CRM. Rodar da raiz: python tests/test_ponto_whatsapp.py"""
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1",
                   "META_APP_SECRET": "segredo-do-app", "META_VERIFY_TOKEN": "palavra",
                   "WA_TOKEN": "token-de-teste", "WA_PHONE_ID": "1234567890"})
for k in ("ANTHROPIC_API_KEY", "ADMIN_EMAIL"):
    os.environ.pop(k, None)
sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=lambda **kw: None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import ponto_whatsapp, whatsapp  # noqa: E402
from app.db import Batida, Empresa, Lead, SessionLocal, Usuario  # noqa: E402
from app.main import app  # noqa: E402

LAT, LNG = -2.5307, -44.3068
enviados = []
whatsapp.enviar_api = lambda para, corpo: (enviados.append((para, corpo)) or (f"wamid.O{len(enviados)}", ""))
n = {"mid": 0}


def aviso(wa, msg):
    n["mid"] += 1
    msg = {"from": wa, "id": f"wamid.IN{n['mid']}", "timestamp": str(int(time.time())), **msg}
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "1234567890"},
        "contacts": [{"wa_id": wa, "profile": {"name": "Ana"}}], "messages": [msg]}}]}]}


def texto(wa, t):
    return aviso(wa, {"type": "text", "text": {"body": t}})


def local(wa, lat=LAT, lng=LNG, **extra):
    return aviso(wa, {"type": "location", "location": {"latitude": lat, "longitude": lng, **extra}})


def postar(cli, dados):
    corpo = json.dumps(dados).encode()
    sig = "sha256=" + hmac.new(b"segredo-do-app", corpo, hashlib.sha256).hexdigest()
    r = cli.post("/webhooks/whatsapp", content=corpo,
                 headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})
    assert r.status_code == 200, r.text
    return enviados[-1][1] if enviados else None


def ultimo_texto():
    c = enviados[-1][1]
    return c["text"]["body"] if c.get("type") == "text" else c["interactive"]["body"]["text"]


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def batidas(uid):
    with SessionLocal() as db:
        return [(b.tipo, b.origem, b.dentro) for b in db.scalars(select(Batida).where(Batida.usuario_id == uid)
                                                                 .order_by(Batida.id))]


perguntas = []
whatsapp.httpx.get = lambda url, **kw: (perguntas.append((url, kw["params"])) or types.SimpleNamespace(
    content=b"1", json=lambda: {"display_phone_number": "+55 98 98515-1050", "id": "1234567890"}))


def main():
    assert ponto_whatsapp.pede_ponto("Ponto") and ponto_whatsapp.pede_ponto("bater o ponto")
    assert ponto_whatsapp.pede_ponto("Saída") and not ponto_whatsapp.pede_ponto("quero saber o preço do ponto")

    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bar A", "nome": "Gil",
                              "email": "gil@a.com", "senha": "segredo1"})
    tg = csrf(g, "/painel/config")
    base = {"csrf": tg, "nome": "Bar A", "lat": str(LAT), "lng": str(LNG), "raio_m": "150",
            "tolerancia_min": "10", "fuso": "America/Sao_Paulo", "bloquear_fora": "1", "aparelho_unico": "1"}
    g.post("/painel/config", data=base)
    g.post("/painel/equipe", data={"csrf": tg, "nome": "Ana Souza", "celular": "98999990001"})
    with SessionLocal() as db:
        aid = db.scalar(select(Usuario.id).where(Usuario.nome == "Ana Souza"))
    assert 'id="ponto-whatsapp"' in g.get("/painel/config").text
    meta = TestClient(app, follow_redirects=False)
    wa = "559899990001"        # celular antigo: o WhatsApp manda sem o 9

    # recurso desligado: a mensagem segue para o CRM (vira lead), nada de ponto
    postar(meta, texto(wa, "ponto"))
    with SessionLocal() as db:
        assert db.scalar(select(Lead).where(Lead.telefone == "98999990001"))
        db.query(Lead).delete()
        db.commit()
    assert not batidas(aid)

    # liga o ponto pelo WhatsApp
    g.post("/painel/config", data={**base, "ponto_whatsapp": "1"})
    with SessionLocal() as db:
        assert db.scalar(select(Empresa)).ponto_whatsapp
    enviados.clear()
    c = postar(meta, texto(wa, "Ponto"))
    assert c["type"] == "interactive" and c["interactive"]["type"] == "location_request_message"
    assert "a sua entrada" in ultimo_texto() and enviados[-1][0] == wa
    with SessionLocal() as db:
        assert not db.scalar(select(Lead))           # funcionário batendo ponto não vira lead

    # lugar escolhido no mapa não vale
    postar(meta, local(wa, name="Shopping", address="Av. X"))
    assert "lugar escolhido no mapa" in ultimo_texto() and not batidas(aid)
    # localização atual: entrada registrada
    postar(meta, local(wa))
    assert ultimo_texto().startswith("✅ Entrada registrada às") and "Bar A" in ultimo_texto()
    assert batidas(aid) == [("entrada", "whatsapp", True)]
    # sem pedir de novo, a localização não vale
    postar(meta, local(wa))
    assert "mande a palavra" in ultimo_texto() and len(batidas(aid)) == 1

    # saída fora da área: bloqueada (a empresa bloqueia ponto fora da área)
    postar(meta, texto(wa, "saída"))
    assert "a sua saída" in ultimo_texto()
    postar(meta, local(wa, lat=LAT + 0.05))
    assert ultimo_texto().startswith("O ponto não foi registrado") and len(batidas(aid)) == 1

    # localização antiga não vale
    postar(meta, texto(wa, "ponto"))
    velho = local(wa)
    velho["entry"][0]["changes"][0]["value"]["messages"][0]["timestamp"] = str(int(time.time()) - 600)
    postar(meta, velho)
    assert "antiga" in ultimo_texto() and len(batidas(aid)) == 1

    # empresa que exige foto: só pelo app
    with SessionLocal() as db:
        db.scalar(select(Empresa)).exigir_foto = True
        db.commit()
    postar(meta, texto(wa, "ponto"))
    assert "pelo app" in ultimo_texto() and "foto" in ultimo_texto()
    with SessionLocal() as db:
        db.scalar(select(Empresa)).exigir_foto = False
        db.commit()

    # botão no app: abre o WhatsApp da plataforma com "ponto" escrito (só com o recurso ligado)
    from app import ponto_whatsapp as pw
    # o número vem da Meta (a linha da Cloud API), não do WhatsApp de suporte do site
    whatsapp._linha.clear()
    perguntas.clear()
    assert whatsapp.numero_da_linha() == "5598985151050" and whatsapp.numero_da_linha() == "5598985151050"
    assert perguntas == [("https://graph.facebook.com/v21.0/1234567890", {"fields": "display_phone_number"})]
    assert "(98) 98515-1050" in g.get("/painel/config").text
    with SessionLocal() as db:
        u = db.get(Usuario, aid)
        u.empresa  # carrega
        link = pw.link(u)
        assert link == "https://wa.me/5598985151050?text=ponto", link
        u.empresa.ponto_whatsapp = False
        assert pw.link(u) == ""
        u.empresa.exigir_foto, u.empresa.ponto_whatsapp = True, True
        assert pw.link(u) == ""                       # foto exigida: só pelo app
        db.rollback()

    # número que não é de funcionário: segue para o CRM normalmente
    postar(meta, texto("5511988887777", "ponto"))
    with SessionLocal() as db:
        assert db.scalar(select(Lead).where(Lead.telefone == "11988887777"))
    print("ok: ponto pelo WhatsApp")


if __name__ == "__main__":
    main()
