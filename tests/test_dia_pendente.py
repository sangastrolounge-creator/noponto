"""Turno que ainda não terminou (hoje mais tarde, ou amanhã) não vira atraso no saldo.
Rodar da raiz: python tests/test_dia_pendente.py"""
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

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import apuracao, regras  # noqa: E402
from app.db import Empresa, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402


def main():
    g = TestClient(app, follow_redirects=False)
    tk = re.search(r'name="csrf" value="([^"]+)"', g.get("/cadastro").text).group(1)
    g.post("/cadastro", data={"csrf": tk, "aceito": "1", "empresa": "Bistrô Sol", "nome": "Gestor",
                              "email": "gestor@bistrosol.com", "senha": "segredo1"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        hoje = regras.hoje(e)
        p = Usuario(empresa_id=e.id, nome="Luis Santos", papel="funcionario", celular="98999990501", na_escala=True)
        db.add(p)
        db.flush()
        ontem = hoje - timedelta(days=1)
        # o turno de hoje começa às 23:59 e só termina amanhã: sempre "ainda não terminou"
        db.add_all([Turno(empresa_id=e.id, usuario_id=p.id, data=ontem, inicio="15:00", fim="22:00"),
                    Turno(empresa_id=e.id, usuario_id=p.id, data=hoje, inicio="23:59", fim="06:59")])
        db.commit()
        r = apuracao.apurar(db, e, ontem, hoje, p.id)[0]
        dias = {d["dia"]: d for d in r["dias"]}
        # ontem: falta (o turno acabou sem batida); hoje: ainda não terminou, sem atraso
        assert dias[ontem]["falta"] and r["faltas"] == 1
        assert not dias[hoje]["falta"] and dias[hoje]["debito"] == 0 and dias[hoje]["previsto"] == 420
        assert r["debito"] == 0 and r["saldo_periodo"] == 0, (r["debito"], r["saldo_periodo"])
    print("ok: turno que ainda não terminou não vira atraso")


if __name__ == "__main__":
    main()
