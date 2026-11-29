"""Equipe -> Enviar link pelo WhatsApp: a mensagem leva o link, como instalar o app (Android e iPhone) e como
usar. Rodar da raiz: python tests/test_convite_whatsapp.py"""
import json
import os
import re
import sys
import tempfile
import types
from html import unescape
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("ANTHROPIC_API_KEY", "ADMIN_EMAIL", "WA_TOKEN", "WA_PHONE_ID"):
    os.environ.pop(k, None)
sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=lambda **kw: None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import lojas  # noqa: E402
from app.db import Config, SessionLocal, Usuario  # noqa: E402
from app.main import app  # noqa: E402


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def mensagem(cli, nome):
    tela = cli.get("/painel/equipe").text
    links = [unescape(x) for x in re.findall(r'href="(https://wa\.me/55\d+\?text=[^"]+)"', tela)]
    textos = [unquote(x.split("?text=", 1)[1]) for x in links]
    achados = [t for t in textos if t.startswith(f"Olá {nome}!")]
    assert len(achados) == 1, textos
    return achados[0]


def main():
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Padaria Sol", "nome": "Gil",
                              "email": "gil@sol.com", "senha": "segredo1"})
    g.post("/painel/equipe", data={"csrf": csrf(g, "/painel/equipe"), "nome": "Ana Souza", "celular": "98999990001"})
    with SessionLocal() as db:
        ana = db.scalar(select(Usuario).where(Usuario.nome == "Ana Souza"))
        assert ana.convite_token
        link = f"/convite/{ana.convite_token}"

    m = mensagem(g, "Ana")
    assert link in m and "Padaria Sol" in m
    # instalação nos dois celulares, sem loja cadastrada: pelo Chrome e pelo Safari
    assert "*Android*" in m and "Chrome" in m and "Instalar app" in m
    assert "*iPhone*" in m and "Safari" in m and "Adicionar à Tela de Início" in m
    # como usar
    for parte in ("Bater ponto", "*Escala*", "*Horas*", "*Ajustes*", "*Mural*", "Sem internet?", "novo link"):
        assert parte in m, parte
    assert "WhatsApp:" not in m          # ponto pelo WhatsApp desligado: não oferece

    # com o app na Play Store (Master -> Lojas), o Android vai para a loja
    with SessionLocal() as db:
        db.merge(Config(chave=lojas.CHAVE, valor=json.dumps({
            "android_pacote": "", "android_sha256": [],
            "play_url": "https://play.google.com/store/apps/details?id=br.com.dataworke"})))
        db.commit()
    m = mensagem(g, "Ana")
    assert "Play Store: https://play.google.com/store/apps/details?id=br.com.dataworke" in m and "Chrome" not in m
    assert "Safari" in m
    print("ok: mensagem do convite pelo WhatsApp com instalação e uso")


if __name__ == "__main__":
    main()
