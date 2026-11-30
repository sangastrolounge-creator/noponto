"""Ponto pela internet (IP do roteador) do local: cadastro da rede, modos "só Wi-Fi" e "Wi-Fi ou GPS",
sugestão de internet nova quando o IP muda. Rodar da raiz: python tests/test_rede_wifi.py"""
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("PUBLIC_URL", "ADMIN_EMAIL"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import push, rede_wifi  # noqa: E402
from app import db as banco  # noqa: E402
from app.db import Alerta, Batida, Empresa, RedeWifi, SessionLocal, Usuario  # noqa: E402
from app.main import app  # noqa: E402

relogio = {"agora": datetime(2026, 11, 16, 11, 0)}
banco.agora = lambda: relogio["agora"]
push.avisar_gestores = lambda *a, **k: None
push.avisar_alertas = lambda *a, **k: None

LOJA, LOJA_NOVO, CELULAR_4G = "200.10.20.30", "200.10.20.99", "177.1.1.1"
DENTRO, LONGE = (-2.5307, -44.3068), (-2.5600, -44.3068)


def passar(minutos=5):
    relogio["agora"] += timedelta(minutes=minutos)


def cliente(ip):
    return TestClient(app, follow_redirects=False, client=(ip, 50000))


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def bater(cli, tk, pos=None):
    corpo = {"lat": pos[0], "lng": pos[1], "precisao": 10} if pos else {}
    passar()
    return cli.post("/app/ponto", json=corpo, headers={"X-CSRF": tk})


def ultima():
    with SessionLocal() as db:
        return db.scalar(select(Batida).order_by(Batida.id.desc()))


def puras():
    assert rede_wifi.normalizar("200.10.20.30") == "200.10.20.30"
    assert rede_wifi.normalizar("::ffff:200.10.20.30") == "200.10.20.30"
    assert rede_wifi.normalizar("2804:14c:1:2:aaaa:bbbb:cccc:dddd") == "2804:14c:1:2::/64"
    assert rede_wifi.normalizar("2804:14c:1:2::99") == "2804:14c:1:2::/64"     # outro aparelho, mesma rede
    assert rede_wifi.normalizar("testclient") is None and rede_wifi.normalizar("") is None
    assert rede_wifi.mostrar("2804:14c:1:2::/64") == "2804:14c:1:2:: (IPv6)"


def main():
    puras()
    g = cliente(LOJA)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bistrô Wi-Fi",
                              "nome": "Gestor", "email": "gestor@bistrowifi.com", "senha": "segredo1"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        e.lat, e.lng, e.raio_m, e.bloquear_fora = DENTRO[0], DENTRO[1], 150, True
        db.commit()
    tg = csrf(g, "/painel/locais")
    logados = {}
    for nome, cel in (("Ana Souza", "98999990901"), ("Bruno Lima", "98999990902")):
        g.post("/painel/equipe", data={"csrf": tg, "nome": nome, "celular": cel})
        with SessionLocal() as db:
            tk = db.scalar(select(Usuario.convite_token).where(Usuario.nome == nome))
        assert tk, nome
        c = cliente(LOJA)
        c.post(f"/convite/{tk}", data={"csrf": csrf(c, f"/convite/{tk}"), "senha": "senha123", "consentimento": "1"})
        logados[nome] = (c, csrf(c, "/app"))
    ana, ta = logados["Ana Souza"]
    bruno, tb = logados["Bruno Lima"]

    def em(c, ip):    # o mesmo celular (mesmos cookies) em outra internet
        x = cliente(ip)
        x.cookies.update(c.cookies)
        return x
    ana_4g, ana_nova, bruno_nova = em(ana, CELULAR_4G), em(ana, LOJA_NOVO), em(bruno, LOJA_NOVO)

    # ---- tela: mostra a internet de quem está acessando; sem rede não liga a conferência
    t = g.get("/painel/locais").text
    assert 'id="wifi"' in t and LOJA in t
    g.post("/painel/config/rede-wifi", data={"csrf": tg, "modo": "wifi"})
    with SessionLocal() as db:
        assert db.scalar(select(Empresa)).rede_modo == ""
    # cadastra a rede de onde o gestor está
    g.post("/painel/rede-wifi/nova", data={"csrf": tg, "local_id": "", "nome": "Wi-Fi Loja"})
    g.post("/painel/rede-wifi/nova", data={"csrf": tg, "local_id": "", "nome": "Wi-Fi Loja"})   # repetida
    with SessionLocal() as db:
        redes = list(db.scalars(select(RedeWifi)))
        assert [(r.rede, r.aprovada, r.local_id, r.nome) for r in redes] == [(LOJA, True, None, "Wi-Fi Loja")]
    g.post("/painel/config/rede-wifi", data={"csrf": tg, "modo": "wifi"})
    with SessionLocal() as db:
        assert db.scalar(select(Empresa)).rede_modo == "wifi"
    assert "USA_REDE = true" in ana.get("/app").text

    # ---- só Wi-Fi: no Wi-Fi da loja vale sem GPS
    r = bater(ana, ta)
    assert r.status_code == 200, r.text
    b = ultima()
    assert (b.tipo, b.dentro, b.rede, b.ip) == ("entrada", True, "Wi-Fi Loja", LOJA)
    # pelo 4G é recusado, mesmo dentro da área; o 4G de uma pessoa só não vira sugestão
    r = bater(ana_4g, ta, DENTRO)
    assert r.status_code == 400 and "Wi-Fi do local" in r.json()["erro"], r.text
    with SessionLocal() as db:
        assert db.scalar(select(Alerta.id).where(Alerta.tipo == "fora_rede"))
        sug = db.scalar(select(RedeWifi).where(RedeWifi.rede == CELULAR_4G))
        assert sug and not sug.aprovada and sug.pessoas
        sug_id = sug.id
    assert "Internet nova para aprovar" not in g.get("/painel/locais").text
    # longe e no 4G: recusado, nada anotado
    r = bater(em(ana, "177.9.9.9"), ta, LONGE)
    assert r.status_code == 400
    with SessionLocal() as db:
        assert not db.scalar(select(RedeWifi.id).where(RedeWifi.rede == "177.9.9.9"))

    # ---- a operadora trocou o IP da loja: duas pessoas dentro da área pela internet nova -> sugestão
    assert bater(ana_nova, ta, DENTRO).status_code == 400
    assert bater(ana_nova, ta, DENTRO).status_code == 400        # a mesma pessoa de novo não conta
    with SessionLocal() as db:
        assert not db.scalar(select(Alerta.id).where(Alerta.tipo == "rede_nova"))
    assert bater(bruno_nova, tb, DENTRO).status_code == 400
    with SessionLocal() as db:
        nova = db.scalar(select(RedeWifi).where(RedeWifi.rede == LOJA_NOVO))
        assert nova and not nova.aprovada
        assert "não está cadastrada" in db.scalar(select(Alerta.texto).where(Alerta.tipo == "rede_nova"))
        nova_id = nova.id
    t = g.get("/painel/locais").text
    assert "Internet nova para aprovar" in t and LOJA_NOVO in t and CELULAR_4G not in t
    g.post(f"/painel/rede-wifi/{sug_id}", data={"csrf": tg, "acao": "remover"})        # o 4G é descartado
    g.post(f"/painel/rede-wifi/{nova_id}", data={"csrf": tg, "acao": "aprovar"})       # a nova é aprovada
    with SessionLocal() as db:
        assert db.get(RedeWifi, sug_id).descartada and db.get(RedeWifi, nova_id).aprovada
    r = bater(ana_nova, ta)
    assert r.status_code == 200, r.text
    assert (ultima().tipo, ultima().rede) == ("saida", "Wi-Fi")

    # ---- Wi-Fi ou GPS: pelo 4G vale a cerca; sem GPS e fora do Wi-Fi não dá para conferir
    g.post("/painel/config/rede-wifi", data={"csrf": tg, "modo": "wifi_gps"})
    r = bater(ana_4g, ta, DENTRO)
    assert r.status_code == 200, r.text
    b = ultima()
    assert (b.dentro, b.rede, b.ip) == (True, "", CELULAR_4G) and b.distancia_m is not None
    r = bater(ana_4g, ta)
    assert r.status_code == 400 and "libere a localização" in r.json()["erro"]
    r = bater(ana, ta)                      # no Wi-Fi da loja, sem GPS
    assert r.status_code == 200 and ultima().rede == "Wi-Fi Loja"

    # ---- desligada: volta a exigir a localização
    g.post("/painel/config/rede-wifi", data={"csrf": tg, "modo": ""})
    r = bater(ana, ta)
    assert r.status_code == 400 and "localização" in r.json()["erro"]
    with SessionLocal() as db:
        assert db.scalar(select(Empresa)).rede_modo == ""
    print("ok: ponto pela internet do local")


if __name__ == "__main__":
    main()
