"""Exportar para a Mastermaq: eventos em Configurações, PONTO.TXT Modelo 1 (31 posições) no Fechamento e anexo
no "Enviar ao contador". Rodar da raiz: python tests/test_mastermaq.py"""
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
    from app.paises import mastermaq
    assert mastermaq._ref(90, "hora", "decimal") == "0001.50" and mastermaq._ref(90, "hora", "hhmm") == "0001.30"
    assert mastermaq._ref(2, "dia", "hhmm") == "0002.00" and mastermaq._ref(-1, "hora", "decimal") == "0000.00"

    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bistrô Mar",
                              "nome": "Gestor", "email": "gestor@bistromar.com", "senha": "segredo1"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        hoje = regras.hoje(e)
        for nome, cel in (("Ana Souza", "98999990801"), ("Bruno Lima", "98999990802")):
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

    # sem os eventos: sem botão, e o endereço leva à configuração
    assert "Arquivo da Mastermaq" not in g.get("/painel/fechamento").text
    r = g.get(f"/painel/fechamento/{fid}/mastermaq")
    assert r.status_code == 303 and r.headers["location"] == "/painel/config#mastermaq"
    assert 'id="mastermaq"' in g.get("/painel/config").text

    # evento repetido é recusado
    tok = csrf(g, "/painel/config")
    g.post("/painel/config/mastermaq", data={"csrf": tok, "ev_falta": "89", "ev_dsr": "089"})
    with SessionLocal() as db:
        assert db.scalar(select(Empresa)).mastermaq == ""
    g.post("/painel/config/mastermaq", data={"csrf": tok, "filial": "1", "unidade": "decimal",
                                             "ev_falta": "89", "ev_dsr": "90", "ev_extra_normal": "100"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        ana = db.scalar(select(Usuario).where(Usuario.nome == "Ana Souza"))
        db.add(DadosRH(empresa_id=e.id, usuario_id=ana.id, matricula="4"))   # Bruno fica sem código
        db.commit()
    assert f'href="/painel/fechamento/{fid}/mastermaq"' in g.get("/painel/fechamento").text
    r = g.get(f"/painel/fechamento/{fid}/mastermaq")
    assert r.status_code == 200 and 'filename="PONTO.TXT"' in r.headers["content-disposition"]
    with SessionLocal() as db:
        ln = next(x for x in db.get(Fechamento, fid).linhas if x.usuario.nome == "Ana Souza")
        faltas, dsr = ln.faltas, ln.dsr_perdidos
    linhas = r.content.decode("ascii").split("\r\n")
    assert linhas[-1] == "" and all(len(x) == 31 for x in linhas[:-1]), [len(x) for x in linhas]
    regs = {x[8:11]: x for x in linhas[:-1]}
    assert faltas > 0 and "089" in regs and "100" not in regs, regs.keys()   # só a Ana; sem extra
    assert set(regs) <= {"089", "090"} and ("090" in regs) == (dsr > 0)
    falta = regs["089"]
    assert falta[0:6] == "000004" and falta[6:8] == "01" and falta[11:18] == f"{faltas:04d}.00"
    assert falta[18:31] == "0000000000.00"
    assert "Bruno Lima" in g.get("/painel/fechamento").text       # aviso de quem ficou fora

    # Enviar ao contador leva o PONTO.TXT junto
    g.post("/painel/config/contador-email", data={"csrf": tok, "email": "folha@escritorio.com.br"})
    g.post(f"/painel/fechamento/{fid}/enviar-contador", data={"csrf": csrf(g, "/painel/fechamento")})
    para, assunto, texto, anexos, resp = enviados[-1]
    assert "PONTO.TXT" in [a[0] for a in anexos] and "MasterFolha" in texto and "Bruno Lima" in texto

    # limpar tudo remove a configuração e o botão
    g.post("/painel/config/mastermaq", data={"csrf": tok})
    assert "Arquivo da Mastermaq" not in g.get("/painel/fechamento").text
    print("ok: exportação para a Mastermaq")


if __name__ == "__main__":
    main()
