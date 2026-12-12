"""Master: excluir empresa de vez (equipe, ponto, escalas, arquivos), com as travas e guardando os registros
que a lei manda guardar (pagamentos e o ARP do REP-P). Rodar da raiz: python tests/test_excluir_empresa.py"""
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1",
                   "ADMIN_EMAIL": "dono@plataforma.com"})

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select, text  # noqa: E402

from app import db as banco  # noqa: E402
from app import regras  # noqa: E402
from app.db import (Alerta, Batida, Empresa, Pagamento, RegistroRep, SessionLocal, Usuario)  # noqa: E402
from app.main import app  # noqa: E402


def novo():
    return TestClient(app, follow_redirects=False)


def csrf(cli, caminho):
    m = re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text)
    assert m, f"sem csrf em {caminho}"
    return m.group(1)


def cadastrar(cli, empresa, email):
    cli.post("/cadastro", data={"csrf": csrf(cli, "/cadastro"), "aceito": "1", "empresa": empresa,
                                "nome": "Gestor " + empresa, "email": email, "senha": "segredo1"})
    with SessionLocal() as db:
        return db.scalar(select(Usuario).where(Usuario.email == email)).empresa_id


def povoar(cli, eid, nome):
    """Equipe, escala, batidas, alerta, histórico e arquivos."""
    tk = csrf(cli, "/painel/equipe")
    cli.post("/painel/equipe", data={"csrf": tk, "nome": nome, "celular": "85999990000"})
    with SessionLocal() as db:
        f = db.scalar(select(Usuario).where(Usuario.empresa_id == eid, Usuario.nome == nome))
        ontem = datetime.combine(date.today() - timedelta(days=1), datetime.min.time())
        regras.lancar_manual(db, f, "entrada", ontem + timedelta(hours=9), "teste")
        regras.lancar_manual(db, f, "saida", ontem + timedelta(hours=17), "teste")
        db.add(Alerta(empresa_id=eid, usuario_id=f.id, tipo="atraso", texto="x", criado_em=banco.agora()))
        db.add(RegistroRep(empresa_id=eid, nsr=1, tipo=2, gravado_em=banco.agora()))
        regras.registrar(db, eid, "Gestor", "teste", "povoar")
        db.commit()
    (banco.PASTA_FOTOS / str(eid)).mkdir(parents=True, exist_ok=True)
    (banco.PASTA_FOTOS / str(eid) / "b1.jpg").write_bytes(b"x")
    (banco.PASTA_DADOS / "perfis").mkdir(parents=True, exist_ok=True)
    (banco.PASTA_DADOS / "perfis" / f"{eid}-9-a.jpg").write_bytes(b"x")


def contar(modelo, eid):
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(modelo).where(modelo.empresa_id == eid))


def excluir(m, eid, **campos):
    m.post(f"/master/empresas/{eid}/excluir", data={"csrf": csrf(m, f"/master/empresas/{eid}"), **campos})
    return m.get("/master").text + m.get(f"/master/empresas/{eid}").text


def main():
    m = novo()
    plataforma = cadastrar(m, "Plataforma", "dono@plataforma.com")
    a_cli, b_cli, c_cli = novo(), novo(), novo()
    a = cadastrar(a_cli, "Bistrô Teste", "a@a.com")
    b = cadastrar(b_cli, "Padaria Lua", "b@b.com")
    c = cadastrar(c_cli, "Cantina Paga", "c@c.com")
    for cli, eid, nome in ((a_cli, a, "Ana"), (b_cli, b, "Bia"), (c_cli, c, "Caio")):
        povoar(cli, eid, nome)
    assert contar(Batida, a) == 2 and contar(Usuario, a) == 2

    t = m.get(f"/master/empresas/{a}").text
    assert 'id="excluir"' in t and "Digite o nome da empresa para confirmar" in t
    assert 'id="excluir"' not in m.get(f"/master/empresas/{plataforma}").text

    # travas: nome errado, a própria empresa, cobrança automática ativa
    excluir(m, a, confirma="Bistro")
    assert contar(Usuario, a) == 2
    excluir(m, plataforma, confirma="Plataforma")
    with SessionLocal() as db:
        assert db.get(Empresa, plataforma)
        db.get(Empresa, b).asaas_assinatura_id = "sub_1"
        db.commit()
    excluir(m, b, confirma="Padaria Lua")
    assert contar(Usuario, b) == 2
    with SessionLocal() as db:
        db.get(Empresa, b).asaas_assinatura_id = ""
        db.commit()

    # empresa de teste: sai tudo, inclusive o ARP (marcado) e os arquivos
    excluir(m, a, confirma="  bistrô   teste ", apagar_arp="1")
    with SessionLocal() as db:
        assert db.get(Empresa, a) is None
        assert not db.execute(text("PRAGMA foreign_key_check")).fetchall()
    for modelo in (Usuario, Batida, Alerta, RegistroRep):
        assert contar(modelo, a) == 0, modelo
    assert not (banco.PASTA_FOTOS / str(a)).exists()
    assert not (banco.PASTA_DADOS / "perfis" / f"{a}-9-a.jpg").exists()
    # a outra empresa não foi tocada
    assert contar(Usuario, b) == 2 and contar(Batida, b) == 2 and contar(RegistroRep, b) == 1
    assert (banco.PASTA_FOTOS / str(b) / "b1.jpg").exists()
    assert b_cli.get("/painel").status_code == 200

    # empresa com pagamento e ARP: ficam o cadastro (bloqueado), os pagamentos e o ARP; o resto sai
    with SessionLocal() as db:
        db.add(Pagamento(empresa_id=c, valor_centavos=5990, status="pago", pago_em=banco.agora()))
        db.commit()
    t = excluir(m, c, confirma="Cantina Paga")
    assert "Ficaram só o cadastro" in t
    with SessionLocal() as db:
        e = db.get(Empresa, c)
        assert e and not e.ativo and "Dados apagados em" in e.obs_master
        assert not db.execute(text("PRAGMA foreign_key_check")).fetchall()
    assert contar(Usuario, c) == 0 and contar(Batida, c) == 0 and contar(Alerta, c) == 0
    assert contar(Pagamento, c) == 1 and contar(RegistroRep, c) == 1
    assert c_cli.get("/painel").status_code in (302, 303, 401)   # a sessão do gestor não vale mais
    print("OK: excluir empresa no Master passou")


if __name__ == "__main__":
    main()
