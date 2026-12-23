"""Aparelho único: o mesmo celular não vira "aparelho novo" quando o navegador perde o cookie, quando a pessoa
abre por outro navegador ou pelo app (traços do aparelho e cópia da identificação no app); o celular de um
colega continua barrado; celulares iguais de pessoas diferentes continuam pedindo liberação ao gestor.
Rodar da raiz: python tests/test_aparelho_digital.py"""
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("PUBLIC_URL", "ADMIN_EMAIL"):
    os.environ.pop(k, None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import regras  # noqa: E402
from app.db import Aparelho, Empresa, Historico, SessionLocal, Usuario  # noqa: E402
from app.main import app  # noqa: E402

UA_CHROME = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
UA_SAMSUNG = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/27.0 "
              "Chrome/125.0 Mobile Safari/537.36")
CEL_ANA = "393|873|2.75|8|5|Mali-G52 MC2|Android 10|America/Fortaleza"
CEL_BIA = "412|915|2.625|8|5|Adreno (TM) 610|Android 10|America/Fortaleza"


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def erro(db, u, token, ua, digital):
    try:
        regras.conferir_aparelho(db, u, token, ua, digital)
        db.commit()
        return ""
    except regras.ErroPonto as ex:
        db.rollback()
        return str(ex)


def main():
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Bistrô", "nome": "Gil",
                              "email": "gil@b.com", "senha": "segredo1"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa))
        e.aparelho_unico = True
        ana, bia, caio = (Usuario(empresa_id=e.id, nome=n) for n in ("Ana", "Bia", "Caio"))
        db.add_all([ana, bia, caio])
        db.commit()
        ana, bia, caio = db.get(Usuario, ana.id), db.get(Usuario, bia.id), db.get(Usuario, caio.id)

        # primeiro aparelho de cada uma fica autorizado, com os traços guardados (em hash)
        assert erro(db, ana, "tok-ana-chrome", UA_CHROME, CEL_ANA) == ""
        assert erro(db, bia, "tok-bia", UA_CHROME, CEL_BIA) == ""
        a1 = db.scalar(select(Aparelho).where(Aparelho.usuario_id == ana.id))
        assert a1.digital == regras.hash_digital(CEL_ANA) and "Mali" not in a1.digital

        # Ana abre pelo Samsung Internet (outro cookie), no mesmo celular: reconhecido, sem pedir liberação
        assert erro(db, ana, "tok-ana-samsung", UA_SAMSUNG, CEL_ANA) == ""
        assert db.scalar(select(Aparelho.situacao).where(Aparelho.token_hash == regras.hash_aparelho("tok-ana-samsung"))) == "autorizado"
        assert db.scalar(select(Historico.id).where(Historico.acao == "aparelho reconhecido"))
        # o navegador apagou o cookie (identificação nova), mesmo celular: reconhecido
        assert erro(db, ana, "tok-ana-novo", UA_CHROME, CEL_ANA) == ""

        # Ana no celular da Bia (cookie da Bia): barrada, como sempre
        assert "outro colaborador" in erro(db, ana, "tok-bia", UA_CHROME, CEL_BIA)
        # Ana no celular da Bia com o cookie apagado (traços da Bia): não é reconhecido, pede liberação
        assert "não é o seu aparelho" in erro(db, ana, "tok-limpo", UA_CHROME, CEL_BIA)
        assert db.scalar(select(Aparelho.situacao).where(Aparelho.token_hash == regras.hash_aparelho("tok-limpo"))) == "pendente"

        # Caio tem um celular igual ao da Ana (mesmo modelo): os traços batem com o de outra pessoa,
        # então um segundo navegador dele não é aceito sozinho (pede liberação ao gestor)
        assert erro(db, caio, "tok-caio", UA_CHROME, CEL_ANA) == ""          # primeiro aparelho do Caio
        assert "não é o seu aparelho" in erro(db, caio, "tok-caio-2", UA_SAMSUNG, CEL_ANA)
        # e a Ana, que agora divide os traços com o Caio, também passa a pedir liberação num navegador novo
        assert "não é o seu aparelho" in erro(db, ana, "tok-ana-3", UA_SAMSUNG, CEL_ANA)

        # sem os traços (navegador antigo): como antes, pede liberação
        assert "não é o seu aparelho" in erro(db, bia, "tok-bia-2", UA_CHROME, "")

        # a cópia da identificação guardada no app vale quando o cookie mudou
        assert regras.escolher_token(db, ana, "cookie-novo", "tok-ana-chrome") == "tok-ana-chrome"
        assert regras.escolher_token(db, ana, "tok-ana-chrome", "qualquer") == "tok-ana-chrome"
        assert regras.escolher_token(db, ana, "", "tok-ana-chrome") == "tok-ana-chrome"
        assert regras.escolher_token(db, ana, "x", "y") == "x"

    # a página do app traz a cópia e os traços para a batida
    t = g.get("/app").text
    assert "AP_PAGINA" in t and "dados.aparelho_digital = DIGITAL" in t
    print("OK: aparelho reconhecido pelos traços passou")


if __name__ == "__main__":
    main()
