"""Folha de ponto: botões para mandar ao colaborador por e-mail e pelo WhatsApp.
Rodar da raiz: python tests/test_folha_envio.py"""
import os
import re
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "ADMIN_EMAIL"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import email_envio, regras  # noqa: E402
from app.db import Config, Empresa, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402

enviados = []
email_envio._mandar = lambda para, assunto, texto: enviados.append((para, assunto, texto))


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def main():
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bistrô Sol",
                              "nome": "Gestor", "email": "gestor@bistrosol.com", "senha": "segredo1"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        hoje = regras.hoje(e)
        p = Usuario(empresa_id=e.id, nome="Ana Souza", papel="funcionario", celular="98999990401",
                    email="ana@exemplo.com.br", na_escala=True)
        db.add(p)
        db.flush()
        for i in range(1, 4):
            db.add(Turno(empresa_id=e.id, usuario_id=p.id, data=hoje - timedelta(days=i), inicio="08:00", fim="12:00"))
        db.commit()
        pid = p.id
    de, ate = (hoje - timedelta(days=3)).isoformat(), hoje.isoformat()
    url = f"/painel/folha?func={pid}&de={de}&ate={ate}"

    # sem SMTP: botão de e-mail aparece travado; o do WhatsApp já abre a conversa com a mensagem pronta
    t = g.get(url).text
    assert "Enviar por e-mail" in t and "disabled" in t.split("Enviar por e-mail")[0].rsplit("<button", 1)[1]
    zap = re.search(r'href="(https://wa\.me/5598999990401\?text=[^"]+)"', t)
    assert zap, "link do WhatsApp"
    msg = unquote(zap.group(1).replace("&amp;", "&"))
    assert "Olá, Ana! Sua folha de ponto" in msg and "Faltas: 3" in msg and "/app/folha" in msg

    # com SMTP: manda o e-mail com o resumo e o link
    with SessionLocal() as db:
        for k, v in (("smtp_host", "smtp.teste"), ("smtp_user", "a@b.com"), ("smtp_senha", "x")):
            db.merge(Config(chave=k, valor=v))
        db.commit()
    t = g.get(url).text
    assert 'action="/painel/folha/email"' in t
    r = g.post("/painel/folha/email", data={"csrf": csrf(g, url), "func": str(pid), "de": de, "ate": ate})
    assert r.status_code == 303 and r.headers["location"].startswith(f"/painel/folha?func={pid}")
    assert len(enviados) == 1 and enviados[0][0] == "ana@exemplo.com.br"
    assert enviados[0][1].startswith("Folha de ponto de") and "Faltas: 3" in enviados[0][2]
    assert "Folha enviada para ana@exemplo.com.br" in g.get(url).text

    # sem e-mail na ficha: não envia
    with SessionLocal() as db:
        db.get(Usuario, pid).email = None
        db.commit()
    assert 'action="/painel/folha/email"' not in g.get(url).text
    g.post("/painel/folha/email", data={"csrf": csrf(g, "/painel/equipe"), "func": str(pid), "de": de, "ate": ate})
    assert len(enviados) == 1
    print("ok: envio da folha por e-mail e WhatsApp")


if __name__ == "__main__":
    main()
