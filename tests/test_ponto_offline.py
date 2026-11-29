"""Ponto sem internet: o app guarda a marcação no celular e envia depois; vale a hora em que foi feita,
corrigida pelo relógio do celular. Rodar da raiz: python tests/test_ponto_offline.py"""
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
from app.db import Batida, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402

DIA = date(2026, 11, 18)
relogio = {"agora": None}
banco.agora = lambda: relogio["agora"]
LAT, LNG = -2.5307, -44.3068


def as_(hora: str, d: date = DIA):
    h, m = hora.split(":")
    relogio["agora"] = datetime(d.year, d.month, d.day, int(h), int(m)) + timedelta(hours=3)   # UTC


def csrf(cli, caminho="/entrar"):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def ms(hora: str, d: date = DIA, celular_adiantado_min: int = 0) -> int:
    """Relógio do celular (em ms), que pode estar errado."""
    h, m = hora.split(":")
    local = datetime(d.year, d.month, d.day, int(h), int(m)) + timedelta(hours=3, minutes=celular_adiantado_min)
    return int(local.timestamp() * 1000)


def main():
    as_("07:00")
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bar A", "nome": "Gil",
                              "email": "gil@a.com", "senha": "segredo1"})
    tg = csrf(g, "/painel/config")
    g.post("/painel/config", data={"csrf": tg, "nome": "Bar A", "lat": str(LAT), "lng": str(LNG), "raio_m": "150",
                                   "tolerancia_min": "10", "fuso": "America/Sao_Paulo"})
    g.post("/painel/equipe", data={"csrf": tg, "nome": "Ana Souza", "celular": "98999990001"})
    with SessionLocal() as db:
        ana_u = db.scalar(select(Usuario).where(Usuario.nome == "Ana Souza"))
        convite, aid, eid = ana_u.convite_token, ana_u.id, ana_u.empresa_id
        db.add(Turno(empresa_id=eid, usuario_id=aid, data=DIA, inicio="08:00", fim="12:00"))
        db.commit()
    ana = TestClient(app, follow_redirects=False)
    ana.post(f"/convite/{convite}", data={"csrf": csrf(ana, f"/convite/{convite}"), "senha": "senha123"})
    t = ana.get("/app").text
    ta = re.search(r'name="csrf" value="([^"]+)"', t).group(1)
    assert 'id="fila-offline"' in t and "ponto-fila-" in t

    def bate(**extra):
        return ana.post("/app/ponto", json={"lat": LAT, "lng": LNG, "precisao": 10, **extra}, headers={"X-CSRF": ta})

    # entrada às 08:02 sem internet; enviada às 09:30 de um celular 7 min adiantado: vale 08:02
    as_("09:30")
    r = bate(offline={"quando_ms": ms("08:02", celular_adiantado_min=7), "agora_ms": ms("09:30", celular_adiantado_min=7)})
    assert r.status_code == 200, r.text
    assert "08:02" in r.json()["mensagem"] and "sem internet" in r.json()["mensagem"]
    with SessionLocal() as db:
        b = db.scalar(select(Batida).where(Batida.usuario_id == aid))
        assert b.tipo == "entrada" and b.momento == datetime(2026, 11, 18, 11, 2) and b.atraso_min == 2
        assert "sem internet" in b.obs and "09:30" in b.obs and b.dentro

    # uma marcação guardada não pode entrar antes da última que já está registrada
    as_("12:01")
    assert bate().status_code == 200                      # saída on-line às 12:01
    as_("12:20")
    r = bate(offline={"quando_ms": ms("11:50"), "agora_ms": ms("12:20")})
    assert r.status_code == 400 and "depois deste horário" in r.json()["erro"]

    # mais de 3 dias guardada: não entra (o gestor lança em Ajuste de ponto)
    r = bate(offline={"quando_ms": ms("08:00", DIA - timedelta(days=4)), "agora_ms": ms("12:20")})
    assert r.status_code == 400 and "3 dias" in r.json()["erro"]
    # hora no futuro (dados trocados): recusado
    r = bate(offline={"quando_ms": ms("13:00"), "agora_ms": ms("12:20")})
    assert r.status_code == 400
    # dados quebrados
    assert bate(offline={"quando_ms": "x"}).status_code == 400

    # duas guardadas em sequência (entrada e saída da tarde), enviadas juntas depois
    as_("19:00")
    assert bate(offline={"quando_ms": ms("14:00"), "agora_ms": ms("19:00")}).status_code == 200
    assert bate(offline={"quando_ms": ms("18:00"), "agora_ms": ms("19:00")}).status_code == 200
    with SessionLocal() as db:
        bs = [(x.tipo, x.momento.strftime("%H:%M")) for x in
              db.scalars(select(Batida).where(Batida.usuario_id == aid).order_by(Batida.momento))]
    assert bs == [("entrada", "11:02"), ("saida", "15:01"), ("entrada", "17:00"), ("saida", "21:00")], bs

    # o service worker guarda a tela de ponto para abrir sem internet
    sw = ana.get("/sw.js").text
    assert 'p === "/app"' in sw and "caches.delete(APP)" in sw
    # sem internet, abrir pelo início ("/") ou pela entrada ("/entrar", onde o app do iPhone começa)
    # também cai na tela de ponto guardada
    assert 'p === "/" || p === "/entrar"' in sw and 'c.match("/app")' in sw
    print("ok: ponto sem internet")


if __name__ == "__main__":
    main()
