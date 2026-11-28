"""Fechamento: botão "Enviar ao contador" manda a planilha do período fechado por e-mail.
Rodar da raiz: python tests/test_enviar_contador.py"""
import os
import re
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "ADMIN_EMAIL"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import email_envio, regras  # noqa: E402
from app.db import Config, Empresa, Fechamento, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402

enviados = []
email_envio._mandar_anexo = lambda para, assunto, texto, anexos, responder_para="": enviados.append(
    (para, assunto, texto, anexos, responder_para))


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def main():
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bistrô Sol",
                              "nome": "Gestor", "email": "gestor@bistrosol.com", "senha": "segredo1"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        hoje = regras.hoje(e)
        p = Usuario(empresa_id=e.id, nome="Ana Souza", papel="funcionario", celular="98999990601", na_escala=True)
        db.add(p)
        db.flush()
        for i in range(2, 5):
            db.add(Turno(empresa_id=e.id, usuario_id=p.id, data=hoje - timedelta(days=i), inicio="08:00", fim="12:00"))
        for k, v in (("smtp_host", "smtp.teste"), ("smtp_user", "a@b.com"), ("smtp_senha", "x")):
            db.merge(Config(chave=k, valor=v))
        db.commit()
    de, ate = (hoje - timedelta(days=4)).isoformat(), (hoje - timedelta(days=2)).isoformat()
    r = g.post("/painel/fechamento", data={"csrf": csrf(g, "/painel/fechamento"), "de": de, "ate": ate})
    assert r.status_code == 303, r.text[:300]
    with SessionLocal() as db:
        fid = db.scalar(select(Fechamento.id))
    assert fid

    # sem e-mail do contador: o botão leva para a configuração
    t = g.get("/painel/fechamento").text
    assert "Enviar ao contador" in t and 'href="/painel/config#contador-email"' in t
    r = g.post(f"/painel/fechamento/{fid}/enviar-contador", data={"csrf": csrf(g, "/painel/fechamento")})
    assert r.headers["location"] == "/painel/config#contador" and not enviados

    # cadastra o e-mail (inválido é recusado) e envia
    g.post("/painel/config/contador-email", data={"csrf": csrf(g, "/painel/config"), "email": "nao-e-email"})
    with SessionLocal() as db:
        assert db.scalar(select(Empresa)).contador_email == ""
    g.post("/painel/config/contador-email", data={"csrf": csrf(g, "/painel/config"),
                                                  "email": "Folha@Escritorio.com.br"})
    t = g.get("/painel/fechamento").text
    assert f'action="/painel/fechamento/{fid}/enviar-contador"' in t
    g.post(f"/painel/fechamento/{fid}/enviar-contador", data={"csrf": csrf(g, "/painel/fechamento")})
    assert len(enviados) == 1
    para, assunto, texto, anexos, resp = enviados[0]
    assert para == "folha@escritorio.com.br" and resp == "gestor@bistrosol.com"
    assert assunto.startswith("Ponto de") and "Faltas no período: 3 dia(s)" in texto and "DSR descontado" in texto
    nome, conteudo, tipo = anexos[0]
    assert nome.endswith(".csv") and tipo == "text/csv"
    csv_txt = conteudo.decode("utf-8-sig")
    assert "Faltas (dias)" in csv_txt and "DSR descontado (dias)" in csv_txt and "Ana Souza" in csv_txt
    assert "Planilha enviada para folha@escritorio.com.br" in g.get("/painel/fechamento").text
    assert "planilha enviada ao contador" in g.get("/painel/historico").text
    print("ok: planilha enviada ao contador")


if __name__ == "__main__":
    main()
