"""Ponto Workefood: conta criada pela nuvem do Workefood, entrada por link de uso único, módulo
retirado, marca própria e links no domínio da marca. Rodar da raiz: python tests/test_workefood.py"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/teste.db".replace("\\", "/")
os.environ["SECRET_KEY"] = "teste"
os.environ["SEM_AGENDADOR"] = "1"
os.environ.pop("PUBLIC_URL", None)
os.environ.pop("ADMIN_EMAIL", None)
SEGREDO = "s" * 40
os.environ["WORKEFOOD_SEGREDO"] = SEGREDO
os.environ["WORKEFOOD_DOMINIO"] = "ponto.workefood.com.br"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import core, workefood  # noqa: E402
from app.core import situacao  # noqa: E402
from app.db import Empresa, Parceiro, SessionLocal, Usuario  # noqa: E402
from app.main import app  # noqa: E402

TENANT = "0b6f1c2e-1111-4a4a-9c9c-123456789abc"


def cli(host="ponto.workefood.com.br"):
    return TestClient(app, follow_redirects=False, base_url=f"http://{host}")


def chamar(c, caminho, dados, chave=SEGREDO, t=None):
    corpo = json.dumps(dados).encode()
    return c.post(caminho, content=corpo, headers={
        "content-type": "application/json",
        "x-workefood-assinatura": workefood.assinatura(corpo, t, chave)})


def main():
    c = cli()
    # A primeira conta da instalação vira a do dono da plataforma; cria antes uma qualquer.
    with SessionLocal() as db:
        from app import master
        master.criar_empresa(db, "Plataforma", "Dono", "dono@plataforma.com", "segredo1")

    # ---- antes de qualquer conta, o endereço já mostra a marca Ponto Workefood
    t = cli().get("/entrar").text
    assert "/static/workefood/logo-tela-clara.png" in t and "Entrar com a conta Workefood" in t

    conta = {"tenant": TENANT, "empresa": "Bar do Zé", "responsavel": "Zé Silva",
             "email": "ze@bar.com", "cpf_cnpj": "12.345.678/0001-90", "ativo": True}

    # ---- sem assinatura, assinatura errada ou velha: recusado
    assert c.post("/integracao/workefood/conta", json=conta).status_code == 401
    assert chamar(c, "/integracao/workefood/conta", conta, chave="x" * 40).status_code == 401
    assert chamar(c, "/integracao/workefood/conta", conta, t=int(time.time()) - 900).status_code == 401
    assert chamar(c, "/integracao/workefood/conta", {**conta, "tenant": "x"}).status_code == 400

    # ---- módulo retirado de quem nunca teve conta: nada é criado
    r = chamar(c, "/integracao/workefood/conta", {**conta, "ativo": False})
    assert r.status_code == 200 and r.json()["criada"] is False

    # ---- cria a conta: cortesia, ligada à marca Ponto Workefood, dono com o e-mail
    r = chamar(c, "/integracao/workefood/conta", conta)
    assert r.status_code == 200 and r.json()["criada"] and r.json()["situacao"] == "cortesia", r.text
    eid = r.json()["empresaId"]
    with SessionLocal() as db:
        e = db.get(Empresa, eid)
        par = db.get(Parceiro, e.parceiro_id)
        assert e.pais == "BR" and e.cpf_cnpj == "12345678000190" and e.workefood_ativo
        assert par.marca_liberada and par.marca_nome == "Ponto Workefood" and par.dominio == "ponto.workefood.com.br"
        dono = db.scalar(select(Usuario).where(Usuario.empresa_id == eid))
        assert dono.dono and dono.gestor and dono.email == "ze@bar.com" and dono.nome == "Zé Silva"

    # ---- de novo: atualiza (não duplica) e troca o nome
    r = chamar(c, "/integracao/workefood/conta", {**conta, "empresa": "Bar do Zé 2"})
    assert r.json()["criada"] is False and r.json()["empresaId"] == eid
    with SessionLocal() as db:
        assert db.get(Empresa, eid).nome == "Bar do Zé 2"
        assert len(list(db.scalars(select(Empresa).where(Empresa.workefood_tenant == TENANT)))) == 1

    # ---- e-mail que já tem conta própria no Data Worke não é tomado; sempre Brasil
    t2 = "0b6f1c2e-2222-4a4a-9c9c-123456789abc"
    r = chamar(c, "/integracao/workefood/conta", {**conta, "tenant": t2, "email": "dono@plataforma.com", "pais": "US"})   # país ignorado
    with SessionLocal() as db:
        e2 = db.get(Empresa, r.json()["empresaId"])
        assert e2.pais == "BR"
        assert db.scalar(select(Usuario).where(Usuario.empresa_id == e2.id)).email is None

    # ---- link de entrada: abre o painel já logado, uma vez só
    assert chamar(c, "/integracao/workefood/entrar", {"tenant": "0b6f1c2e-9999-4a4a-9c9c-123456789abc"}).status_code == 404
    r = chamar(c, "/integracao/workefood/entrar", {"tenant": TENANT})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("https://ponto.workefood.com.br/integracao/workefood/sso/")
    caminho = url.split("ponto.workefood.com.br", 1)[1]
    nav = cli()
    r = nav.get(caminho)
    assert r.status_code in (302, 303) and r.headers["location"] == "/painel"
    tela = nav.get("/painel")
    assert tela.status_code == 200 and "Bar do Zé 2" in tela.text
    assert "Ponto Workefood" in tela.text       # marca própria no domínio da marca
    assert "/static/workefood/icone-512.png" in tela.text and "/static/icone-512.png" not in tela.text   # menu recolhido
    assert cli().get(caminho).headers["location"] == "/entrar"   # uso único
    assert cli().get("/integracao/workefood/sso/inventado").headers["location"] == "/entrar"

    # ---- tela Assinatura: sem cobrança aqui, aponta para a área do cliente do Workefood
    a = nav.get("/painel/assinatura").text
    assert "workefood.com.br/cliente" in a and "Ir para o pagamento" not in a

    # ---- links no domínio da marca (não no endereço do Data Worke)
    core.PUBLIC_URL = "https://dataworke.com.br"
    try:
        from starlette.requests import Request
        req = Request({"type": "http", "headers": [(b"host", b"ponto.workefood.com.br")], "path": "/", "query_string": b""})
        assert core.base_url(req) == "https://ponto.workefood.com.br"
        req = Request({"type": "http", "headers": [(b"host", b"dataworke.com.br")], "path": "/", "query_string": b""})
        assert core.base_url(req) == "https://dataworke.com.br"
    finally:
        core.PUBLIC_URL = ""

    # ---- módulo retirado: a empresa vence (depois da carência o painel fecha); o ponto continua
    r = chamar(c, "/integracao/workefood/conta", {**conta, "ativo": False})
    assert r.status_code == 200
    with SessionLocal() as db:
        e = db.get(Empresa, eid)
        assert not e.isenta and not e.workefood_ativo and e.pago_ate is not None
        from datetime import timedelta
        e.pago_ate = e.pago_ate - timedelta(days=60)    # passou a carência
        db.commit()
        assert situacao(db.get(Empresa, eid)) == "vencida"
    assert nav.get("/painel").headers["location"] == "/painel/assinatura"
    assert "não está ativo" in nav.get("/painel/assinatura").text

    # ---- contratou de novo: volta a cortesia
    r = chamar(c, "/integracao/workefood/conta", conta)
    assert r.json()["situacao"] == "cortesia"
    assert nav.get("/painel").status_code == 200

    # ---- o endereço do Ponto Workefood abre direto o login (sem página de vendas nem cadastro)
    assert cli().get("/").headers["location"] == "/entrar"
    assert cli().get("/cadastro").headers["location"] == "/entrar"
    entrar = cli().get("/entrar").text
    assert "Entrar com a conta Workefood" in entrar and "https://workefood.com.br/cliente/?abrir=ponto" in entrar
    assert "/static/workefood/logo-tela-clara.png" in entrar and "/static/workefood/icone-192.png" in entrar
    assert "Criar conta grátis" not in entrar and "Data Worke" not in entrar
    m = cli().get("/manifest.webmanifest").json()
    assert m["name"] == "Ponto Workefood" and "workefood/icone-192" in m["icons"][0]["src"]
    assert "Entrar com a conta Workefood" not in cli("dataworke.com.br").get("/entrar").text
    assert "Ponto Workefood" not in cli("dataworke.com.br").get("/manifest.webmanifest").json()["name"]
    assert cli("dataworke.com.br").get("/").status_code == 200

    # ---- sem segredo configurado, as rotas não existem
    os.environ["WORKEFOOD_SEGREDO"] = ""
    try:
        assert chamar(c, "/integracao/workefood/conta", conta).status_code == 404
    finally:
        os.environ["WORKEFOOD_SEGREDO"] = SEGREDO
    print("ok: Ponto Workefood")


if __name__ == "__main__":
    main()
