"""Botão de ajuda no canto das telas do gestor: aparece com a chave do Claude, sabe a tela aberta, usa o guia de uso
e abre chamado no CRM quando a pessoa conta um problema. O atendente do WhatsApp usa o mesmo guia.
Rodar da raiz: python tests/test_ajuda_painel.py"""
import os
import re
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("ANTHROPIC_API_KEY", "ADMIN_EMAIL"):
    os.environ.pop(k, None)

roteiro = []
pedidos = []


class _Msgs:
    def create(self, **kw):
        pedidos.append(kw)
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text",
                                                                    text=roteiro.pop(0) if roteiro else "Oi!")])


sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=lambda **kw: types.SimpleNamespace(messages=_Msgs()))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import revisor, whatsapp_robo  # noqa: E402
from app.db import Config, Empresa, Lead, LeadTarefa, SessionLocal  # noqa: E402
from app.guia_uso import GUIA  # noqa: E402
from app.main import app  # noqa: E402


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def main():
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bistrô Sol",
                              "nome": "Carla Gestora", "email": "carla@bistrosol.com", "senha": "segredo1"})

    # sem a chave do Claude o botão não aparece e a rota recusa
    t = g.get("/painel").text
    assert 'id="aj-botao"' not in t
    tok = csrf(g, "/painel/equipe")
    r = g.post("/painel/ajuda/mensagem", json={"texto": "Oi"}, headers={"X-CSRF": tok})
    assert r.status_code == 503, r.text

    with SessionLocal() as db:
        db.merge(Config(chave=revisor.CHAVE_CONFIG, valor="sk-teste"))
        db.commit()

    t = g.get("/painel/fechamento").text
    assert 'id="aj-botao"' in t and "/painel/ajuda/mensagem" in t and "Como mando a folha ao contador?" in t

    # sem o token da sessão: recusado
    r = g.post("/painel/ajuda/mensagem", json={"texto": "Oi"})
    assert r.status_code == 403 and not pedidos

    # pergunta comum: o Claude recebe a tela aberta, quem pergunta e o guia de uso
    roteiro.append("Em Fechamento, toque em **Enviar ao contador** na linha do período.")
    r = g.post("/painel/ajuda/mensagem", headers={"X-CSRF": tok}, json={
        "texto": "Como mando a planilha para o contador?", "caminho": "/painel/fechamento", "titulo": "Fechamento",
        "historico": [{"papel": "eu", "texto": "Oi"}, {"papel": "ele", "texto": "Oi! Em que posso ajudar?"}]})
    j = r.json()
    assert r.status_code == 200 and j["resposta"] == "Em Fechamento, toque em Enviar ao contador na linha do período."
    assert not j["chamado"]
    p = pedidos[-1]
    assert "Tela aberta agora: Fechamento (endereço /painel/fechamento)" in p["system"]
    assert "Carla, dono da conta da empresa Bistrô Sol" in p["system"] and GUIA in p["system"]
    assert [m["role"] for m in p["messages"]] == ["user", "assistant", "user"]
    assert p["messages"][-1]["content"] == "Como mando a planilha para o contador?"
    with SessionLocal() as db:
        assert db.scalar(select(LeadTarefa)) is None

    # endereço de fora do painel não entra no texto do Claude
    g.post("/painel/ajuda/mensagem", headers={"X-CSRF": tok}, json={"texto": "Oi", "caminho": "https://x.com/a"})
    assert "(endereço /painel)" in pedidos[-1]["system"]

    # problema no sistema: abre chamado no CRM (o lead da empresa é criado) e a marca não chega à pessoa
    roteiro.append("Entendi, vou abrir um chamado para o time verificar.\n#chamado Batida da Ana no dia 20 não aparece")
    r = g.post("/painel/ajuda/mensagem", headers={"X-CSRF": tok}, json={
        "texto": "A batida da Ana do dia 20 sumiu", "caminho": "/painel/ponto", "titulo": "Ponto"})
    j = r.json()
    assert j["chamado"] and "#chamado" not in j["resposta"] and j["resposta"].startswith("Entendi")
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        ld = db.scalar(select(Lead).where(Lead.empresa_id == e.id))
        assert ld and ld.origem == "suporte" and ld.etapa == "cliente" and ld.email == "carla@bistrosol.com"
        tarefas = [x.titulo for x in db.scalars(select(LeadTarefa).where(LeadTarefa.lead_id == ld.id))]
        assert tarefas == ["Problema no sistema: Batida da Ana no dia 20 não aparece"], tarefas

    # segundo chamado usa o mesmo lead
    roteiro.append("Vou passar para o time.\n#chamado Tela de escala com erro")
    g.post("/painel/ajuda/mensagem", headers={"X-CSRF": tok}, json={"texto": "A escala deu erro"})
    with SessionLocal() as db:
        assert len(list(db.scalars(select(Lead)))) == 1 and len(list(db.scalars(select(LeadTarefa)))) == 2

    # empresa dos EUA: por enquanto sem o botão
    with SessionLocal() as db:
        db.scalar(select(Empresa)).pais = "US"
        db.commit()
    n = len(pedidos)
    r = g.post("/painel/ajuda/mensagem", headers={"X-CSRF": tok}, json={"texto": "Help"})
    assert r.status_code == 503 and len(pedidos) == n
    with SessionLocal() as db:
        db.scalar(select(Empresa)).pais = "BR"
        db.commit()

    # atendente do WhatsApp: quem já é cliente recebe o mesmo guia (com as novidades)
    with SessionLocal() as db:
        whatsapp_robo.perguntar(db, [{"role": "user", "content": "Como mando ao contador?"}],
                                quem="Carla, gestor da empresa Bistrô Sol")
    s = pedidos[-1]["system"]
    assert GUIA in s and "Enviar ao contador" in s and "{guia}" not in s
    # vendedor (site e WhatsApp de quem ainda não é cliente) conhece as novidades
    with SessionLocal() as db:
        whatsapp_robo.perguntar(db, [{"role": "user", "content": "O que vocês fazem?"}])
    s = pedidos[-1]["system"]
    assert "Enviar ao contador" in s and "planilha modelo" in s and GUIA not in s
    print("ok: botão de ajuda do painel e guia do atendente")


if __name__ == "__main__":
    main()
