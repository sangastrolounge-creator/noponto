"""Exportar para a Domínio Folha: rubricas em Configurações, arquivo de lançamentos (registro 10, 48 posições)
no Fechamento e anexo no "Enviar ao contador". Rodar da raiz: python tests/test_dominio.py"""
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
from app.db import Config, DadosRH, Empresa, Fechamento, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402

enviados = []
email_envio._mandar_anexo = lambda para, assunto, texto, anexos, responder_para="": enviados.append(
    (para, assunto, texto, anexos, responder_para))


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def main():
    from app.paises import dominio
    assert dominio._valor(90, "decimal") == "000000150" and dominio._valor(90, "hhmm") == "000000130"
    assert dominio._valor(605, "hhmm") == "000001005" and dominio._valor(-5, "decimal") == "000000000"

    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bistrô Lua",
                              "nome": "Gestor", "email": "gestor@bistrolua.com", "senha": "segredo1"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        hoje = regras.hoje(e)
        for nome, cel in (("Ana Souza", "98999990701"), ("Bruno Lima", "98999990702")):
            p = Usuario(empresa_id=e.id, nome=nome, papel="funcionario", celular=cel, na_escala=True)
            db.add(p)
            db.flush()
            for i in range(2, 5):
                db.add(Turno(empresa_id=e.id, usuario_id=p.id, data=hoje - timedelta(days=i),
                             inicio="08:00", fim="12:00"))
        for k, v in (("smtp_host", "smtp.teste"), ("smtp_user", "a@b.com"), ("smtp_senha", "x")):
            db.merge(Config(chave=k, valor=v))
        db.commit()
    de, ate = (hoje - timedelta(days=4)).isoformat(), (hoje - timedelta(days=2)).isoformat()
    r = g.post("/painel/fechamento", data={"csrf": csrf(g, "/painel/fechamento"), "de": de, "ate": ate})
    assert r.status_code == 303, r.text[:300]
    with SessionLocal() as db:
        fid = db.scalar(select(Fechamento.id))
    assert fid

    # sem as rubricas: sem botão, e o endereço leva à configuração
    assert "Arquivo da Domínio" not in g.get("/painel/fechamento").text
    r = g.get(f"/painel/fechamento/{fid}/dominio")
    assert r.status_code == 303 and r.headers["location"] == "/painel/config#dominio"
    assert 'id="dominio"' in g.get("/painel/config").text

    # rubrica repetida é recusada
    tok = csrf(g, "/painel/config")
    g.post("/painel/config/dominio", data={"csrf": tok, "empresa": "77", "ev_falta": "8", "ev_dsr": "08"})
    with SessionLocal() as db:
        assert db.scalar(select(Empresa)).dominio == ""
    g.post("/painel/config/dominio", data={"csrf": tok, "empresa": "0077", "unidade": "decimal", "processo": "11",
                                           "ev_falta": "8", "ev_dsr": "9", "ev_extra_normal": "150"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        ana = db.scalar(select(Usuario).where(Usuario.nome == "Ana Souza"))
        db.add(DadosRH(empresa_id=e.id, usuario_id=ana.id, matricula="0015"))   # Bruno fica sem código
        db.commit()
    t = g.get("/painel/fechamento").text
    assert f'href="/painel/fechamento/{fid}/dominio"' in t
    r = g.get(f"/painel/fechamento/{fid}/dominio")
    with SessionLocal() as db:
        f = db.get(Fechamento, fid)
        comp = f.fim.strftime("%Y%m")
        ln = next(x for x in f.linhas if x.usuario.nome == "Ana Souza")
        falta_min, dsr_min = ln.falta_min, ln.dsr_perdido_min
    assert r.status_code == 200 and f'filename="dominio-lancamentos-{comp}.txt"' in r.headers["content-disposition"]
    linhas = r.content.decode("ascii").split("\r\n")
    assert linhas[-1] == "" and all(len(x) == 48 for x in linhas[:-1]), [len(x) for x in linhas]
    regs = {x[18:27]: x for x in linhas[:-1]}
    assert set(regs) == {"000000008", "000000009"}, regs.keys()    # só a Ana; sem extra, a 150 não vai
    falta = regs["000000008"]
    assert falta[0:2] == "10" and falta[2:12] == "0000000015" and falta[12:18] == comp
    assert falta[27:29] == "11" and falta[38:48] == "0000000077"
    assert falta_min > 0 and int(falta[29:38]) == round(falta_min * 100 / 60)
    assert int(regs["000000009"][29:38]) == round(dsr_min * 100 / 60)
    assert "Bruno Lima" in g.get("/painel/fechamento").text       # aviso de quem ficou fora

    # horas e minutos, processo complementar
    g.post("/painel/config/dominio", data={"csrf": tok, "empresa": "77", "unidade": "hhmm", "processo": "42",
                                           "ev_falta": "8"})
    x = g.get(f"/painel/fechamento/{fid}/dominio").content.decode("ascii").split("\r\n")[0]
    assert x[27:29] == "42" and int(x[29:38]) == (falta_min // 60) * 100 + falta_min % 60

    # Enviar ao contador leva o arquivo da Domínio junto
    g.post("/painel/config/contador-email", data={"csrf": tok, "email": "folha@escritorio.com.br"})
    g.post(f"/painel/fechamento/{fid}/enviar-contador", data={"csrf": csrf(g, "/painel/fechamento")})
    para, assunto, texto, anexos, resp = enviados[-1]
    assert f"dominio-lancamentos-{comp}.txt" in [a[0] for a in anexos] and "Domínio Folha" in texto
    assert "Bruno Lima" in texto and "horas e minutos" in texto

    # limpar tudo remove a configuração e o botão
    g.post("/painel/config/dominio", data={"csrf": tok})
    assert "Arquivo da Domínio" not in g.get("/painel/fechamento").text
    print("ok: exportação para a Domínio")


if __name__ == "__main__":
    main()
