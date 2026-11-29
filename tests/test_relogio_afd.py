"""Relógio de ponto físico: importar o AFD (Portaria 671 e 1510), com prévia, sequência entrada/saída,
repetidas puladas, período fechado e quem não tem CPF/PIS. Rodar da raiz: python tests/test_relogio_afd.py"""
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "SEM_AGENDADOR": "1", "IDIOMA_PADRAO": "pt"})
for k in ("PUBLIC_URL", "ADMIN_EMAIL", "ASAAS_API_KEY"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import db as banco  # noqa: E402
from app.db import Batida, DadosRH, Fechamento, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402

DIA = date(2026, 11, 10)
banco.agora = lambda: datetime(2026, 11, 20, 15, 0)      # 20/11 12:00 em Brasília


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def l671(nsr, quando, cpf):
    return f"{nsr:09d}3{quando}-0300{cpf.rjust(12, '0')}ABCD"


def l1510(nsr, ddmmaaaa, hhmm, pis):
    return f"{nsr:09d}3{ddmmaaaa}{hhmm}{pis.rjust(12, '0')}"


def main():
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bar A", "nome": "Gil",
                              "email": "gil@a.com", "senha": "segredo1"})
    tg = csrf(g, "/painel/config")
    g.post("/painel/config", data={"csrf": tg, "nome": "Bar A", "lat": "-2.53", "lng": "-44.30", "raio_m": "150",
                                   "tolerancia_min": "10", "fuso": "America/Sao_Paulo"})
    for nome, cel in (("Ana Souza", "98999990001"), ("Bruno Lima", "98999990002")):
        g.post("/painel/equipe", data={"csrf": tg, "nome": nome, "celular": cel})
    with SessionLocal() as db:
        ids = {u.nome.split()[0]: u for u in db.scalars(select(Usuario).where(Usuario.papel == "funcionario"))}
        eid = ids["Ana"].empresa_id
        db.add(DadosRH(empresa_id=eid, usuario_id=ids["Ana"].id, cpf="12345678901"))
        db.add(DadosRH(empresa_id=eid, usuario_id=ids["Bruno"].id, pis="10987654321"))
        db.add(Turno(empresa_id=eid, usuario_id=ids["Ana"].id, data=DIA, inicio="08:00", fim="17:00",
                     intervalo_min=60))
        db.commit()
        ana, bruno = ids["Ana"].id, ids["Bruno"].id
    assert "/painel/ponto/relogio" in g.get("/painel").text
    assert "Tire o AFD do relógio" in g.get("/painel/ponto/relogio").text

    cab = "000000000" + "1" + "1" + "12345678000190" + "0" * 14 + "BAR A".ljust(150) + "00004004330012345"
    afd = "\r\n".join([
        cab,
        l671(1, "2026-11-10T08:07:00", "12345678901"),
        l671(2, "2026-11-10T12:00:00", "12345678901"),
        l671(3, "2026-11-10T12:00:00", "12345678901"),       # repetida no mesmo minuto
        l671(4, "2026-11-10T13:01:00", "12345678901"),
        l671(5, "2026-11-10T17:03:00", "12345678901"),
        l671(6, "2026-11-10T09:00:00", "99999999999"),       # sem cadastro
        l671(7, "2026-09-01T09:00:00", "12345678901"),       # fora das datas
        "lixo",
    ]) + "\r\n"
    tok = csrf(g, "/painel/ponto/relogio")
    r = g.post("/painel/ponto/relogio", data={"csrf": tok, "de": "2026-11-01", "ate": "2026-11-20"},
               files={"arquivo": ("AFD.txt", afd.encode("latin-1"), "text/plain")})
    t = r.text
    assert r.status_code == 200 and "Prévia: 4 marcação(ões) para importar" in t, t[:2000]
    assert "Ana Souza" in t and "CPF 99999999999" in t and "1 repetida(s), 1 fora das datas" in t
    assert "Portaria 671" in t and "CNPJ do arquivo é diferente" not in t
    with SessionLocal() as db:
        assert not db.scalar(select(Batida))           # a prévia não grava nada

    conteudo = re.search(r'<textarea name="conteudo" hidden>(.*?)</textarea>', t, re.S).group(1)
    import html
    r = g.post("/painel/ponto/relogio", data={"csrf": tok, "de": "2026-11-01", "ate": "2026-11-20",
                                              "confirmar": "1", "conteudo": html.unescape(conteudo)})
    assert r.status_code == 303 and r.headers["location"] == "/painel/ponto/relogio"
    with SessionLocal() as db:
        bs = list(db.scalars(select(Batida).where(Batida.usuario_id == ana).order_by(Batida.momento)))
        assert [(b.tipo, b.momento.strftime("%H:%M")) for b in bs] == [
            ("entrada", "11:07"), ("saida", "15:00"), ("entrada", "16:01"), ("saida", "20:03")]
        assert all(b.origem == "relogio" and b.dia == DIA for b in bs) and "NSR 1" in bs[0].obs
        assert bs[0].atraso_min == 7 and bs[0].turno_id
    assert "relógio de ponto" in g.get("/painel/historico").text

    # o mesmo arquivo de novo: tudo repetido, nada entra
    r = g.post("/painel/ponto/relogio", data={"csrf": tok, "de": "2026-11-01", "ate": "2026-11-20"},
               files={"arquivo": ("AFD.txt", afd.encode("latin-1"), "text/plain")})
    assert "Prévia: 0 marcação(ões)" in r.text and "5 repetida(s)" in r.text and "Importar 0" not in r.text

    # relógio antigo (Portaria 1510), pelo PIS; um dia em período já fechado fica de fora
    with SessionLocal() as db:
        db.add(Fechamento(empresa_id=eid, inicio=date(2026, 11, 1), fim=date(2026, 11, 5), criado_por="Gil"))
        db.commit()
    afd2 = "\r\n".join([l1510(1, "04112026", "0800", "10987654321"),
                        l1510(2, "11112026", "0900", "10987654321"), l1510(3, "11112026", "1800", "10987654321")])
    r = g.post("/painel/ponto/relogio", data={"csrf": tok, "de": "2026-11-01", "ate": "2026-11-20", "confirmar": "1",
                                              "conteudo": afd2})
    assert r.status_code == 303
    with SessionLocal() as db:
        bs = [(b.tipo, b.momento.strftime("%d %H:%M")) for b in
              db.scalars(select(Batida).where(Batida.usuario_id == bruno).order_by(Batida.momento))]
    assert bs == [("entrada", "11 12:00"), ("saida", "11 21:00")], bs

    # arquivo que não é AFD
    r = g.post("/painel/ponto/relogio", data={"csrf": tok},
               files={"arquivo": ("x.txt", b"nada a ver", "text/plain")})
    assert r.status_code == 400 and "Não achei marcações" in r.text
    print("ok: relógio de ponto (AFD)")


if __name__ == "__main__":
    main()
