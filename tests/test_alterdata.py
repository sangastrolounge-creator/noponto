"""Exportar para o Alterdata DP: códigos em Configurações, arquivo MOV.DP no Fechamento (128 posições por linha)
e anexo no "Enviar ao contador". Rodar da raiz: python tests/test_alterdata.py"""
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

    # sem os códigos: sem botão, e o endereço leva à configuração
    t = g.get("/painel/fechamento").text
    assert "Arquivo do Alterdata" not in t
    r = g.get(f"/painel/fechamento/{fid}/alterdata")
    assert r.status_code == 303 and r.headers["location"] == "/painel/config#alterdata"
    assert 'id="alterdata"' in g.get("/painel/config").text

    # código repetido é recusado
    tok = csrf(g, "/painel/config")
    g.post("/painel/config/alterdata", data={"csrf": tok, "empresa": "464", "ev_falta": "201", "ev_dsr": "201"})
    with SessionLocal() as db:
        assert db.scalar(select(Empresa)).alterdata == ""
    # salva os códigos; CNPJ da empresa e PIS/matrícula da funcionária
    g.post("/painel/config/alterdata", data={"csrf": tok, "empresa": "00464", "departamento": "2",
                                             "unidade": "min", "ev_falta": "201", "ev_dsr": "202",
                                             "ev_extra_normal": "101"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        e.cpf_cnpj = "12.345.678/0001-90"
        ana = db.scalar(select(Usuario).where(Usuario.nome == "Ana Souza"))
        db.add(DadosRH(empresa_id=e.id, usuario_id=ana.id, matricula="22", pis="12345678901"))
        db.commit()
    t = g.get("/painel/fechamento").text
    assert f'href="/painel/fechamento/{fid}/alterdata"' in t
    r = g.get(f"/painel/fechamento/{fid}/alterdata")
    assert r.status_code == 200 and 'filename="MOV.DP"' in r.headers["content-disposition"]
    linhas = r.content.decode("ascii").split("\r\n")
    assert linhas[-1] == "" and all(len(x) == 128 for x in linhas[:-1]), [len(x) for x in linhas]
    regs = {x[37:40]: x for x in linhas[:-1]}
    assert set(regs) == {"201", "202"}, regs.keys()       # sem extra: o evento 101 não vai
    falta = regs["201"]
    with SessionLocal() as db:
        f = db.get(Fechamento, fid)
        ln = f.linhas[0]
        ref1, ref2 = falta[11:17], falta[17:23]
        assert ref1 == f.fim.replace(day=1).strftime("%d%m%y") and ref2[2:] == f.fim.strftime("%m%y")
        assert int(falta[40:54]) == ln.falta_min * 100 and ln.falta_min > 0
        assert int(regs["202"][40:54]) == ln.dsr_perdido_min * 100
    assert falta[0:6] == "000001" and falta[6:11] == "00464" and falta[54:60] == "000022" and falta[60] == "M"
    assert falta[61:75] == "12345678000190" and falta[75:86] == "12345678901" and falta[86:90] == "0002"
    assert falta[124:128] == "NNNN"

    # horas com decimais: 1 h = 100 (1,00)
    g.post("/painel/config/alterdata", data={"csrf": tok, "empresa": "464", "unidade": "hora", "ev_falta": "201"})
    linhas = g.get(f"/painel/fechamento/{fid}/alterdata").content.decode("ascii").split("\r\n")
    with SessionLocal() as db:
        assert int(linhas[0][40:54]) == round(db.get(Fechamento, fid).linhas[0].falta_min * 100 / 60)

    # Enviar ao contador leva o MOV.DP junto
    g.post("/painel/config/contador-email", data={"csrf": tok, "email": "folha@escritorio.com.br"})
    g.post(f"/painel/fechamento/{fid}/enviar-contador", data={"csrf": csrf(g, "/painel/fechamento")})
    para, assunto, texto, anexos, resp = enviados[-1]
    assert [a[0] for a in anexos][1] == "MOV.DP" and "Alterdata" in texto

    # limpar tudo remove a configuração e o botão
    g.post("/painel/config/alterdata", data={"csrf": tok})
    assert "Arquivo do Alterdata" not in g.get("/painel/fechamento").text
    print("ok: exportação para o Alterdata")


if __name__ == "__main__":
    main()
