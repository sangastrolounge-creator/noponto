"""Coleta automática do relógio de ponto (Control iD iDClass): coletor criado no painel, instalador com o
código, API do coletor (estado, AFD, equipe, erro), tela com a situação e, onde houver PowerShell (pwsh),
o próprio coletor.ps1 rodando contra um relógio iDClass simulado e o Data Worke de verdade (uvicorn).
Rodar da raiz: python tests/test_relogio_coletor.py"""
import base64
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "SEM_AGENDADOR": "1", "IDIOMA_PADRAO": "pt"})
for k in ("PUBLIC_URL", "ADMIN_EMAIL", "ASAAS_API_KEY"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import db as banco  # noqa: E402
from app.db import Batida, DadosRH, RelogioColetor, SessionLocal, Usuario  # noqa: E402
from app.main import app  # noqa: E402

banco.agora = lambda: datetime(2026, 11, 20, 15, 0)      # 20/11 12:00 em Brasília


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def l671(nsr, quando, cpf):
    return f"{nsr:09d}3{quando}-0300{cpf.rjust(12, '0')}ABCD"


def afd(*linhas):
    cab = "000000000" + "1" + "1" + "12345678000190" + "0" * 14 + "BAR A".ljust(150) + "00004004330012345"
    return ("\r\n".join([cab, *linhas]) + "\r\n").encode("latin-1")


def api(cli, metodo, caminho, token, corpo=None):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    return cli.request(metodo, caminho, headers=h, json=corpo)


# ------------------------------------------------------------------ relógio iDClass simulado
class Relogio:
    def __init__(self):
        self.senha = "segredo"
        self.usuarios = {12345678901: "Ana Souza"}
        self.linhas = []
        self.adicionados = []
        self.pedidos_afd = []


REL = Relogio()


class Tratador(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        corpo = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        cmd = u.path.strip("/").removesuffix(".fcgi")
        if cmd == "login":
            if corpo.get("login") == "admin" and corpo.get("password") == REL.senha:
                return self._json({"session": "S123"})
            return self._json({"error": "Login ou senha inválidos", "code": 1}, 401)
        if q.get("session") != ["S123"]:
            return self._json({"error": "Sessão inválida"}, 401)
        m671 = q.get("mode") == ["671"]
        if cmd == "logout":
            return self._json({})
        if cmd == "get_about":
            return self._json({"nSerie": "00004004330012345", "versionFW": 260})
        if cmd == "get_afd":
            d = corpo["initial_date"]
            inicio = date(d["year"], d["month"], d["day"])
            REL.pedidos_afd.append((inicio, m671))
            linhas = [x for x in REL.linhas if date.fromisoformat(x[10:20]) >= inicio]
            b = afd(*linhas)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if cmd == "load_users":
            ids = sorted(REL.usuarios)
            ini, lim = corpo.get("offset", 0), corpo.get("limit", 100)
            return self._json({"count": len(ids), "users": [{"cpf": i, "name": REL.usuarios[i]}
                                                            for i in ids[ini:ini + lim]]})
        if cmd == "add_users":
            assert m671
            for x in corpo["users"]:
                REL.usuarios[int(x["cpf"])] = x["name"]
                REL.adicionados.append(x)
            return self._json({})
        return self._json({"error": "comando desconhecido"}, 404)


def porta_livre():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main():
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bar A", "nome": "Gil",
                              "email": "gil@a.com", "senha": "segredo1"})
    tg = csrf(g, "/painel/config")
    for nome, cel in (("Ana Souza", "98999990001"), ("Carla Dias", "98999990003")):
        g.post("/painel/equipe", data={"csrf": tg, "nome": nome, "celular": cel})
    with SessionLocal() as db:
        ids = {u.nome.split()[0]: u for u in db.scalars(select(Usuario).where(Usuario.papel == "funcionario"))}
        eid = ids["Ana"].empresa_id
        db.add(DadosRH(empresa_id=eid, usuario_id=ids["Ana"].id, cpf="12345678901"))
        db.add(DadosRH(empresa_id=eid, usuario_id=ids["Carla"].id, cpf="22233344455"))
        db.commit()
        ana = ids["Ana"].id

    # ---- painel: criar o coletor e baixar o instalador (com o código)
    tela = g.get("/painel/ponto/relogio").text
    assert "Coleta automática pela rede" in tela and "Criar coletor" in tela
    g.post("/painel/ponto/relogio/coletores", data={"csrf": tg, "nome": "Relógio da entrada"})
    tela = g.get("/painel/ponto/relogio").text
    assert "Aguardando instalação" in tela and "Baixar o instalador" in tela
    with SessionLocal() as db:
        cid = db.scalar(select(RelogioColetor.id))
    z = g.get(f"/painel/ponto/relogio/coletores/{cid}/instalador.zip")
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(z.content)) as arq:
        nomes = set(arq.namelist())
        assert {"ColetorDataWorke/coletor.ps1", "ColetorDataWorke/Instalar coletor Data Worke.bat",
                "ColetorDataWorke/LEIA-ME.txt", "ColetorDataWorke/config.inicial.json"} <= nomes
        cfg_ini = json.loads(arq.read("ColetorDataWorke/config.inicial.json"))
    token = cfg_ini["codigo"]
    assert token.startswith("dwc_") and cfg_ini["nome"] == "Relógio da entrada"
    with SessionLocal() as db:
        assert db.get(RelogioColetor, cid).token_hash != token        # só o hash fica guardado

    # outro gestor (outra empresa) não baixa nem mexe
    h = TestClient(app, follow_redirects=False)
    h.post("/cadastro", data={"csrf": csrf(h, "/cadastro"), "aceito": "1", "empresa": "Loja B", "nome": "Hugo",
                              "email": "hugo@b.com", "senha": "segredo2"})
    assert h.get(f"/painel/ponto/relogio/coletores/{cid}/instalador.zip").status_code == 303
    th = csrf(h, "/painel/config")
    h.post(f"/painel/ponto/relogio/coletores/{cid}", data={"csrf": th, "acao": "remover"})
    with SessionLocal() as db:
        assert db.get(RelogioColetor, cid)

    # ---- API: sem código, código errado
    assert api(g, "GET", "/api/relogio/v1/estado", "").status_code == 401
    assert api(g, "GET", "/api/relogio/v1/estado", "dwc_errado").status_code == 401
    est = api(g, "GET", "/api/relogio/v1/estado", token).json()
    assert est["desde"] == "2026-11-01" and est["enviar_equipe"] is False   # primeira vez: o período aberto
    assert "Funcionando" in g.get("/painel/ponto/relogio").text

    # ---- API: AFD
    corpo = {"afd_b64": base64.b64encode(afd(
        l671(1, "2026-11-10T08:00:00", "12345678901"),
        l671(2, "2026-11-10T17:00:00", "12345678901"),
        l671(3, "2026-11-10T09:00:00", "99999999999"),
    )).decode(), "serie": "00004004330012345", "versao": "1.0"}
    r = api(g, "POST", "/api/relogio/v1/afd", token, corpo).json()
    assert r["importadas"] == 2 and r["sem_cadastro"] == 1 and r["marcacoes_no_arquivo"] == 3
    assert api(g, "POST", "/api/relogio/v1/afd", token, corpo).json()["importadas"] == 0   # repetidas
    assert api(g, "POST", "/api/relogio/v1/afd", token, {"afd_b64": "@@@"}).status_code == 400
    with SessionLocal() as db:
        bs = list(db.scalars(select(Batida).where(Batida.usuario_id == ana).order_by(Batida.momento)))
        assert [b.tipo for b in bs] == ["entrada", "saida"] and all(b.origem == "relogio" for b in bs)
        c = db.get(RelogioColetor, cid)
        assert c.importadas == 2 and c.ultimo_nsr == 3 and c.serie == "00004004330012345"
        assert "CPF 99999999999" in c.sem_cadastro
    tela = g.get("/painel/ponto/relogio").text
    assert "Relógio nº 00004004330012345" in tela and "CPF 99999999999" in tela
    assert "pela coleta automática" in g.get("/painel/historico").text
    # depois da primeira coleta: uma semana para trás
    assert api(g, "GET", "/api/relogio/v1/estado", token).json()["desde"] == "2026-11-13"

    # ---- API: equipe (só com a opção ligada)
    assert api(g, "GET", "/api/relogio/v1/equipe", token).json() == {"pessoas": []}
    g.post(f"/painel/ponto/relogio/coletores/{cid}", data={"csrf": tg, "acao": "equipe_ligar"})
    pessoas = api(g, "GET", "/api/relogio/v1/equipe", token).json()["pessoas"]
    assert {"nome": "Carla Dias", "cpf": "22233344455", "pis": ""} in pessoas and len(pessoas) == 2
    assert api(g, "GET", "/api/relogio/v1/estado", token).json()["enviar_equipe"] is True

    # ---- API: erro do coletor aparece na tela
    api(g, "POST", "/api/relogio/v1/erro", token, {"erro": "Não consegui entrar no relógio", "versao": "1.0"})
    tela = g.get("/painel/ponto/relogio").text
    assert "Com erro" in tela and "Não consegui entrar no relógio" in tela

    # ---- sem contato há mais de uma hora
    agora = banco.agora
    banco.agora = lambda: datetime(2026, 11, 20, 17, 30)
    assert "Sem contato desde" in g.get("/painel/ponto/relogio").text
    banco.agora = agora

    # ---- o coletor de verdade (PowerShell) contra o relógio simulado
    pwsh = shutil.which("pwsh")
    if pwsh:
        rodar_coletor(pwsh, token, ana)
    else:
        print("(sem pwsh: o teste do coletor.ps1 roda no CI)")

    # ---- novo instalador troca o código; remover desliga
    g.post(f"/painel/ponto/relogio/coletores/{cid}", data={"csrf": tg, "acao": "novo_codigo"})
    assert api(g, "GET", "/api/relogio/v1/estado", token).status_code == 401
    g.post(f"/painel/ponto/relogio/coletores/{cid}", data={"csrf": tg, "acao": "remover"})
    with SessionLocal() as db:
        assert not db.get(RelogioColetor, cid)
    assert "coletor do relógio removido" in g.get("/painel/historico").text
    print("OK test_relogio_coletor")


def rodar_coletor(pwsh: str, token: str, ana: int):
    import uvicorn
    p_srv, p_rel = porta_livre(), porta_livre()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=p_srv, lifespan="off", log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    rel = ThreadingHTTPServer(("127.0.0.1", p_rel), Tratador)
    threading.Thread(target=rel.serve_forever, daemon=True).start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    REL.linhas = [l671(10, "2026-11-05T08:00:00", "12345678901"),     # antes do "desde": não vem
                  l671(11, "2026-11-18T08:02:00", "12345678901"),
                  l671(12, "2026-11-18T16:58:00", "12345678901")]
    pasta = Path(tempfile.mkdtemp())
    cfg = pasta / "config.json"

    def escrever(senha):
        cfg.write_text(json.dumps({"servidor": f"http://127.0.0.1:{p_srv}", "codigo": "texto:" + token,
                                   "nome": "Relógio da entrada", "relogio": f"127.0.0.1:{p_rel}",
                                   "usuario": "admin", "senha": "texto:" + senha, "protocolo": "http"}),
                       encoding="utf-8")

    def rodar():
        return subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-File",
                               str(RAIZ / "app" / "coletor" / "coletor.ps1"), "-Config", str(cfg), "-Testar"],
                              capture_output=True, text=True, timeout=120)

    escrever("segredo")
    r = rodar()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 nova(s) no Data Worke" in r.stdout, r.stdout
    assert REL.pedidos_afd[-1] == (date(2026, 11, 13), True)
    assert [x["cpf"] for x in REL.adicionados] == [22233344455] and REL.adicionados[0]["name"] == "Carla Dias"
    with SessionLocal() as db:
        novas = list(db.scalars(select(Batida).where(Batida.usuario_id == ana, Batida.dia == date(2026, 11, 18))))
        assert len(novas) == 2
        c = db.scalar(select(RelogioColetor))
        assert c.erro == "" and c.versao == "1.0"
    assert "coletor.log" in {x.name for x in pasta.iterdir()}
    # de novo: nada novo, ninguém a cadastrar
    r = rodar()
    assert r.returncode == 0 and "0 nova(s)" in r.stdout and len(REL.adicionados) == 1, r.stdout + r.stderr
    # senha errada: sai com erro e o Data Worke fica sabendo
    escrever("errada")
    r = rodar()
    assert r.returncode == 1 and "Não consegui entrar no relógio" in r.stdout, r.stdout + r.stderr
    with SessionLocal() as db:
        assert "Não consegui entrar no relógio" in db.scalar(select(RelogioColetor)).erro
    srv.should_exit = True
    rel.shutdown()


if __name__ == "__main__":
    main()
