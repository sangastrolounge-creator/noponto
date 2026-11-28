"""Empresa de testes: criada pelo Master com 20 colaboradores fictícios, mês anterior fechado e mês atual em
aberto; volta ao formato original pelo botão e sozinha uma vez por dia, depois das 03:00.
Rodar da raiz: python tests/test_empresa_teste.py"""
import os
import re
import sys
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1",
                   "ADMIN_EMAIL": "dono@plataforma.com"})

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import db as banco  # noqa: E402
from app import empresa_teste, regras  # noqa: E402
from app.db import (Ausencia, Batida, Config, Empresa, Fechamento, FechamentoLinha, SessionLocal,  # noqa: E402
                    Turno, Usuario)
from app.main import app  # noqa: E402


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def retrato(db, eid):
    """O que define a empresa: pessoas, turnos, batidas, fechamento e assinaturas."""
    return (db.scalar(select(func.count(Usuario.id)).where(Usuario.empresa_id == eid)),
            db.scalar(select(func.count(Turno.id)).where(Turno.empresa_id == eid)),
            db.scalar(select(func.count(Batida.id)).where(Batida.empresa_id == eid)),
            db.scalar(select(func.count(Fechamento.id)).where(Fechamento.empresa_id == eid)),
            db.scalar(select(func.count(FechamentoLinha.id)).where(FechamentoLinha.empresa_id == eid,
                                                                    FechamentoLinha.aceite_em.is_not(None))))


def main():
    m = TestClient(app, follow_redirects=False)
    m.post("/cadastro", data={"csrf": csrf(m, "/cadastro"), "aceito": "1", "empresa": "Plataforma", "nome": "Dono",
                              "email": "dono@plataforma.com", "senha": "segredo1"})
    t = m.get("/master").text
    assert "Criar a empresa de testes" in t and "Entrar na empresa de testes" not in t

    r = m.post("/master/empresa-teste", data={"csrf": csrf(m, "/master")})
    assert r.status_code == 303 and r.headers["location"] == "/master"
    with SessionLocal() as db:
        eid = empresa_teste.empresa_id(db)
        e = db.get(Empresa, eid)
        assert e and e.nome == empresa_teste.NOME and e.isenta and e.lat and not e.contador_email
        hoje = regras.para_local(e, banco.agora()).date()
        ini_ant = (hoje.replace(day=1) - timedelta(days=1)).replace(day=1)
        fim_ant = hoje.replace(day=1) - timedelta(days=1)
        equipe = list(db.scalars(select(Usuario).where(Usuario.empresa_id == eid, Usuario.papel == "funcionario")))
        assert len(equipe) == 20
        assert all(u.foto_perfil and (banco.PASTA_DADOS / "perfis" / u.foto_perfil).exists() for u in equipe)
        assert all(not u.email and u.celular.startswith("00") for u in equipe)   # nada sai para fora
        gestor = db.scalar(select(Usuario).where(Usuario.empresa_id == eid, Usuario.papel == "gestor"))
        assert gestor.dono and not gestor.senha_hash
        # mês anterior fechado, mês atual em aberto
        fs = list(db.scalars(select(Fechamento).where(Fechamento.empresa_id == eid)))
        assert [(f.inicio, f.fim) for f in fs] == [(ini_ant, fim_ant)], [(f.inicio, f.fim) for f in fs]
        linhas = {db.get(Usuario, ln.usuario_id).nome: ln for ln in fs[0].linhas}
        assert len(linhas) == 20
        assert sum(1 for ln in linhas.values() if ln.aceite_em) == 16
        assert linhas["Elaine Cristina Moraes"].faltas == 1 and linhas["Elaine Cristina Moraes"].dsr_perdidos >= 1
        assert linhas["Isabela Castro Pinheiro"].dias_ausencia >= 1 and linhas["Isabela Castro Pinheiro"].faltas == 0
        assert linhas["Marcos Paulo Freitas"].noturno > 0
        assert linhas["Amanda Ribeiro Costa"].trabalhado > 0
        assert db.scalar(select(Ausencia).where(Ausencia.empresa_id == eid, Ausencia.tipo == "atestado"))
        # ponto batido até agora, nada no futuro; escala até o fim do mês
        agora_l = regras.para_local(e, banco.agora())
        ultima = db.scalar(select(func.max(Batida.momento)).where(Batida.empresa_id == eid))
        assert regras.para_local(e, ultima) <= agora_l
        assert db.scalar(select(func.min(Batida.dia)).where(Batida.empresa_id == eid)) >= ini_ant
        fim_mes = (hoje.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        assert db.scalar(select(func.max(Turno.data)).where(Turno.empresa_id == eid)) == fim_mes
        antes = retrato(db, eid)
        gid = gestor.id

    # o Master entra como suporte e vê o aviso de empresa de testes e a equipe com fotos
    t = m.get("/master").text
    assert "Entrar na empresa de testes" in t and "Restaurar agora" in t
    r = m.post(f"/master/empresas/{eid}/entrar", data={"csrf": csrf(m, "/master")})
    assert r.headers["location"] == "/painel"
    t = m.get("/painel/equipe").text
    assert "Empresa de testes." in t and "Amanda Ribeiro Costa" in t and "Wesley Nogueira Prado" in t
    assert m.get("/painel/fechamento").status_code == 200
    f_id = fs[0].id
    assert m.get(f"/painel/fechamento/{f_id}/planilha.csv").status_code == 200

    # alguém mexe: renomeia, apaga gente, bate ponto, muda regra
    with SessionLocal() as db:
        e = db.get(Empresa, eid)
        e.nome, e.controle, e.contador_email = "Mexeram aqui", "banco", "alguem@exemplo.com"
        for u in list(db.scalars(select(Usuario).where(Usuario.empresa_id == eid, Usuario.papel == "funcionario")))[:3]:
            u.ativo = False
            u.nome = "Apagado"
        db.add(Batida(empresa_id=eid, usuario_id=gid, tipo="entrada", momento=banco.agora(), dia=hoje))
        db.commit()

    # botão Restaurar: volta igualzinho, com o mesmo id (o suporte continua dentro)
    m.post("/master/voltar", data={"csrf": csrf(m, "/painel")})
    m.post("/master/empresa-teste", data={"csrf": csrf(m, "/master")})
    with SessionLocal() as db:
        assert empresa_teste.empresa_id(db) == eid
        e = db.get(Empresa, eid)
        assert e.nome == empresa_teste.NOME and e.controle == "extra" and not e.contador_email
        assert retrato(db, eid) == antes, (retrato(db, eid), antes)
        assert db.scalar(select(Usuario.id).where(Usuario.empresa_id == eid, Usuario.papel == "gestor")) == gid
        assert not db.scalar(select(Usuario).where(Usuario.empresa_id == eid, Usuario.nome == "Apagado"))
        fotos = list((banco.PASTA_DADOS / "perfis").glob(f"{eid}-*"))
        assert len(fotos) == 20, len(fotos)   # as fotos antigas saíram

    # sozinha: uma vez por dia, só depois das 03:00
    with SessionLocal() as db:
        db.get(Empresa, eid).nome = "Mexeram de novo"
        db.merge(Config(chave=empresa_teste.CHAVE_DIA, valor=(hoje - timedelta(days=1)).isoformat()))
        db.commit()
    assert not empresa_teste.restaurar_se_preciso(datetime.combine(hoje, time(2, 30)))
    with SessionLocal() as db:
        assert db.get(Empresa, eid).nome == "Mexeram de novo"
    assert empresa_teste.restaurar_se_preciso(datetime.combine(hoje, time(3, 5)))
    assert not empresa_teste.restaurar_se_preciso(datetime.combine(hoje, time(9, 0)))   # já foi hoje
    with SessionLocal() as db:
        assert db.get(Empresa, eid).nome == empresa_teste.NOME and retrato(db, eid) == antes

    # senhas de acesso: aparecem só na tela do Master; gestor entra no painel e a colaboradora no app
    r = m.post("/master/empresa-teste/senhas", data={"csrf": csrf(m, "/master")})
    assert r.status_code == 200, r.status_code
    campos = re.findall(r'readonly value="([^"]+)"', r.text)
    email, senha_g, celular, senha_c = campos[:4]
    assert email == empresa_teste.GESTOR_EMAIL and celular.startswith("00")
    g = TestClient(app, follow_redirects=False)
    r = g.post("/entrar", data={"csrf": csrf(g, "/entrar"), "login": email, "senha": senha_g})
    assert r.status_code == 303 and r.headers["location"].startswith("/painel"), r.headers.get("location")
    assert "Empresa de testes." in g.get("/painel/equipe").text
    c = TestClient(app, follow_redirects=False)
    r = c.post("/entrar", data={"csrf": csrf(c, "/entrar"), "login": celular, "senha": senha_c})
    assert r.status_code == 303 and r.headers["location"].startswith("/app"), r.headers.get("location")
    assert c.get("/app").status_code == 200
    with SessionLocal() as db:
        assert not db.get(Empresa, eid).bloquear_fora     # ponto de teste vale de qualquer lugar
    # a restauração apaga as senhas
    m.post("/master/empresa-teste", data={"csrf": csrf(m, "/master")})
    g2 = TestClient(app, follow_redirects=False)
    r = g2.post("/entrar", data={"csrf": csrf(g2, "/entrar"), "login": email, "senha": senha_g})
    assert r.status_code == 400

    # outra empresa não é afetada pela restauração
    with SessionLocal() as db:
        outra = db.scalar(select(Empresa).where(Empresa.nome == "Plataforma"))
        assert outra and outra.id != eid and db.scalar(select(func.count(Usuario.id)).where(
            Usuario.empresa_id == outra.id)) >= 1
        assert "Empresa de testes." not in m.get("/painel").text
    print("ok: empresa de testes")


if __name__ == "__main__":
    main()
