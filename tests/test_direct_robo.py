"""Robô no direct do Instagram e no Messenger. Rodar da raiz: python tests/test_direct_robo.py"""
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1",
                   "ADMIN_EMAIL": "dono@plataforma.com",
                   "META_APP_SECRET": "segredo-do-app", "META_VERIFY_TOKEN": "palavra"})
for k in ("ANTHROPIC_API_KEY", "META_IG_TOKEN", "META_PAGE_TOKEN", "WA_TOKEN", "WA_PHONE_ID"):
    os.environ.pop(k, None)

roteiro = []
pedidos = []


class _Msgs:
    def create(self, **kw):
        pedidos.append(kw)
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=roteiro.pop(0) if roteiro else "Oi!")])


sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=lambda **kw: types.SimpleNamespace(messages=_Msgs()))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import instagram, revisor, social_robo  # noqa: E402
from app.db import Config, Lead, LeadAtividade, LeadTarefa, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

IG = "17841400000000001"     # o @data.worke
PAGINA = "1459698573895589"  # a página do Facebook
enviados = []


class _Resp:
    def __init__(self, n):
        self.status_code, self.text = 200, "{}"
        self._n = n

    def json(self):
        return {"message_id": f"mid.robo{self._n}"}


tokens_usados = []


def falso_post(url, params=None, json=None, timeout=None):
    enviados.append((url, json))
    tokens_usados.append((params or {}).get("access_token"))
    return _Resp(len(enviados))


class _Contas:
    status_code = 200

    def json(self):
        return {"data": [{"id": "999", "access_token": "OUTRA"}, {"id": "1459698573895589", "access_token": "TOKEN-DA-PAGINA"}]}


def falso_get(url, params=None, timeout=None):
    assert url.endswith("/me/accounts") and params["access_token"] == "EAA-token-de-teste"
    return _Contas()


social_robo.httpx = types.SimpleNamespace(post=falso_post, get=falso_get, HTTPError=Exception)
instagram.perfil = lambda igsid: {"username": "padaria.sol", "name": "Padaria Sol"}
instagram.perfil_messenger = lambda psid: {"username": "", "name": "Carlos Lima"}


def aviso(obj, conta, pessoa, texto, mid, eco=False):
    msg = {"mid": mid, "text": texto}
    if eco:
        msg["is_echo"] = True
    de, para = (conta, pessoa) if eco else (pessoa, conta)
    return {"object": obj, "entry": [{"id": conta, "time": 1, "messaging": [
        {"sender": {"id": de}, "recipient": {"id": para}, "timestamp": 1, "message": msg}]}]}


def postar(cli, dados):
    corpo = json.dumps(dados).encode()
    sig = "sha256=" + hmac.new(b"segredo-do-app", corpo, hashlib.sha256).hexdigest()
    return cli.post("/webhooks/instagram", content=corpo,
                    headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig})


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def tipos(lid):
    with SessionLocal() as db:
        return [a.tipo for a in db.scalars(select(LeadAtividade).where(
            LeadAtividade.lead_id == lid, LeadAtividade.tipo.in_(social_robo.ENTRADA + social_robo.SAIDA))
            .order_by(LeadAtividade.id))]


def main():
    m = TestClient(app, follow_redirects=False)
    m.post("/cadastro", data={"csrf": csrf(m, "/cadastro"), "aceito": "1", "empresa": "Plataforma", "nome": "Dono",
                              "email": "dono@plataforma.com", "senha": "segredo1"})
    meta = TestClient(app, follow_redirects=False)
    with SessionLocal() as db:
        db.merge(Config(chave=revisor.CHAVE_CONFIG, valor="sk-teste"))
        db.commit()

    # sem o token da página o botão fica bloqueado e o robô não liga
    t = m.get("/master/rastreamento").text
    assert "Ligar o robô do Instagram e do Messenger" in t and "Falta META_PAGE_TOKEN" in t
    m.post("/master/rastreamento/direct-robo", data={"csrf": csrf(m, "/master/rastreamento"), "ligar": "1"})
    with SessionLocal() as db:
        assert not social_robo.ligado(db)

    # robô desligado: a mensagem vira lead, ninguém responde
    postar(meta, aviso("instagram", IG, "7001", "Como funciona o ponto eletrônico?", "i1"))
    assert enviados == [] and pedidos == []

    os.environ["META_PAGE_TOKEN"] = "EAA-token-de-teste"     # token do usuário do sistema
    os.environ["META_PAGE_ID"] = "1459698573895589"
    m.post("/master/rastreamento/direct-robo", data={"csrf": csrf(m, "/master/rastreamento"), "ligar": "1"})
    assert "Desligar o robô do Instagram e do Messenger" in m.get("/master/rastreamento").text

    # Instagram: responde com o link do teste e guarda a empresa na ficha
    roteiro.append("Oi! Sou o assistente virtual. O funcionário bate pelo celular. [TESTE]\n#dados funcionarios=9")
    postar(meta, aviso("instagram", IG, "7001", "Tenho 9 funcionários, quero testar", "i2"))
    assert len(enviados) == 1
    url, corpo = enviados[0]
    assert url.endswith("/me/messages") and corpo["recipient"] == {"id": "7001"}
    assert tokens_usados == ["TOKEN-DA-PAGINA"]   # envia com o token da página, não com o do usuário do sistema
    texto = corpo["message"]["text"]
    assert "utm_source=instagram" in texto and "[TESTE]" not in texto and "#dados" not in texto
    assert "direct do Instagram" in pedidos[-1]["system"] and "WHATSAPP oficial" not in pedidos[-1]["system"]
    hist = pedidos[-1]["messages"]
    assert hist[0]["role"] == "user" and "Como funciona" in hist[0]["content"] and "9 funcionários" in hist[0]["content"]
    with SessionLocal() as db:
        ld = db.scalar(select(Lead).where(Lead.instagram_id == "7001"))
        assert ld.funcionarios == 9 and not ld.robo_pausado
        lid = ld.id
    assert tipos(lid) == ["instagram", "instagram", "direct_robo"]

    # o eco da resposta do robô não pausa nem duplica
    postar(meta, aviso("instagram", IG, "7001", texto, "mid.robo1", eco=True))
    postar(meta, aviso("instagram", IG, "7001", texto, "eco-sem-registro", eco=True))
    assert tipos(lid) == ["instagram", "instagram", "direct_robo"]
    with SessionLocal() as db:
        assert not db.get(Lead, lid).robo_pausado

    # alguém do time responde pelo Business Suite: entra no histórico e o robô para
    postar(meta, aviso("instagram", IG, "7001", "Oi, aqui é o Eney! Posso te ligar?", "t1", eco=True))
    n = len(enviados)
    postar(meta, aviso("instagram", IG, "7001", "Pode sim", "i3"))
    assert len(enviados) == n
    with SessionLocal() as db:
        assert db.get(Lead, lid).robo_pausado
    assert tipos(lid)[-2:] == ["direct_time", "instagram"]
    ficha = m.get(f"/master/crm/{lid}").text
    assert "Devolver para o robô" in ficha and "Resposta pelo Business Suite" in ficha

    # devolver para o robô: ele responde a última mensagem
    roteiro.append("Combinado! O Eney te liga hoje.")
    m.post(f"/master/crm/{lid}/direct/robo", data={"csrf": csrf(m, f"/master/crm/{lid}"), "ligar": "1"})
    assert len(enviados) == n + 1 and tipos(lid)[-1] == "direct_robo"

    # Messenger: lead de origem Facebook; pedir uma demonstração passa para o time
    roteiro.append("Claro! Vou chamar alguém do time agora. [HUMANO]")
    postar(meta, aviso("page", PAGINA, "8001", "Posso agendar uma demonstração?", "f1"))
    with SessionLocal() as db:
        ld = db.scalar(select(Lead).where(Lead.instagram_id == "8001"))
        assert ld.origem == "facebook" and ld.nome == "Carlos Lima" and ld.robo_pausado
        assert db.scalar(select(LeadTarefa).where(LeadTarefa.lead_id == ld.id,
                                                  LeadTarefa.titulo == "Atender no Messenger (pediu uma pessoa)"))
        assert tipos(ld.id) == ["messenger", "direct_robo"]
    assert "Messenger do Facebook" in pedidos[-1]["system"]
    assert "[HUMANO]" not in enviados[-1][1]["message"]["text"]

    # conversa com a caixa de entrada da Meta: a mensagem chega "em espera"; entra no CRM, o robô assume e responde
    instagram.perfil = lambda igsid: {"username": "hotel.mar", "name": "Hotel Mar"}
    roteiro.append("Oi! Para hotel funciona muito bem. [TESTE]")
    espera = aviso("instagram", IG, "7002", "Tenho um hotel e quero saber mais", "s1")
    ent = espera["entry"][0]
    ent["standby"] = ent.pop("messaging")
    n = len(enviados)
    postar(meta, espera)
    assert [u.rsplit("/", 1)[-1] for u, _ in enviados[n:]] == ["take_thread_control", "messages"], enviados[n:]
    with SessionLocal() as db:
        ld = db.scalar(select(Lead).where(Lead.instagram_id == "7002"))
        assert ld and tipos(ld.id) == ["instagram", "direct_robo"]

    # eco da automação (ESCALA) para quem ainda não é lead: ignorado
    postar(meta, aviso("instagram", IG, "9999", "Oi! Aqui é o Eney", "e1", eco=True))
    with SessionLocal() as db:
        assert not db.scalar(select(Lead).where(Lead.instagram_id == "9999"))
    print("ok: robô no direct do Instagram e no Messenger")


if __name__ == "__main__":
    main()
