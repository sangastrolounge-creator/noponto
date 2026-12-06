"""Camada de regras por país (fusão Brasil + EUA, etapa 2). Rodar da raiz: python tests/test_paises.py"""
import os
import re
import sys
import tempfile
import types
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("ANTHROPIC_API_KEY", "ADMIN_EMAIL", "ASAAS_API_KEY", "PUBLIC_URL"):
    os.environ.pop(k, None)
sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=lambda **kw: None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import apuracao, calendario, paises  # noqa: E402
from app.db import Empresa, Plano, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.paises import br  # noqa: E402


def contrato():
    for pais in paises.PAISES:
        m = paises.regras_de(pais)
        faltando = [n for n in paises.CONTRATO if not hasattr(m, n)]
        assert not faltando, (pais, faltando)
        assert m.CODIGO == pais


def codigo():
    assert paises.codigo(None) == "BR" and paises.codigo("") == "BR" and paises.codigo("xx") == "BR"
    assert paises.codigo(" br ") == "BR"
    assert paises.codigo(types.SimpleNamespace(pais="BR")) == "BR"
    assert paises.codigo(types.SimpleNamespace(pais=None)) == "BR"
    assert paises.regras_de(Empresa(pais="BR")) is br
    assert paises.regras_de(None) is br


def brasil_igual_ao_antigo():
    """A versão brasileira só aponta para o código que já existia: o resultado é o mesmo."""
    for ano in (2025, 2026, 2027):
        assert br.feriados(ano) == apuracao.feriados_nacionais(ano)
        assert br.facultativos(ano) == calendario.facultativos(ano)
        assert br.comemorativas(ano) == calendario.comemorativas(ano)
    e = Empresa(pais="BR")
    d = date(2026, 11, 26)
    assert br.inicio_semana(e, d) == apuracao.inicio_semana(e, d)
    assert (br.MOEDA, br.IDIOMA, br.COBRANCA) == ("BRL", "pt", "asaas")


def cadastro_vira_brasil():
    cli = TestClient(app, follow_redirects=False)
    tok = re.search(r'name="csrf" value="([^"]+)"', cli.get("/cadastro").text).group(1)
    cli.post("/cadastro", data={"csrf": tok, "aceito": "1", "empresa": "Bar do Teste", "nome": "Ana",
                                "email": "ana@teste.com", "senha": "segredo1"})
    with SessionLocal() as db:
        e = db.scalar(select(Empresa).where(Empresa.nome == "Bar do Teste"))
        assert e is not None and e.pais == "BR"
        assert paises.regras_de(e) is br
        planos = db.scalars(select(Plano)).all()
        db.add(Plano(nome="Novo"))
        db.flush()
        planos = db.scalars(select(Plano)).all()
        assert all(p.pais == "BR" for p in planos)
        # o calendário da empresa continua com os feriados e facultativos do Brasil
        mapa = calendario.datas_do_ano(db, e, 2026)
        assert ("nacional", "Tiradentes") in mapa[date(2026, 4, 21)]
        assert any(t == "facultativo" for t, _n in mapa[date(2026, 2, 17)])  # Carnaval


def telas_usam_a_camada():
    """As telas pedem as regras ao país da empresa; só a camada chama os módulos de regra."""
    proibido = re.compile(r"apuracao\.(apurar|fechar|periodo_aberto|feriados_nacionais|inicio_semana)\(|"
                          r"from \.apuracao import [^\n]*feriados_nacionais")
    achados = []
    for p in sorted((RAIZ / "app").rglob("*.py")):
        if p.name == "apuracao.py" or "paises" in p.parts:
            continue
        for n, linha in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if proibido.search(linha):
                achados.append(f"{p.relative_to(RAIZ)}:{n}: {linha.strip()}")
    assert not achados, "\n".join(achados)


def paraguai():
    """Fase 1 do Paraguai: módulo com o contrato, calendário da Lei 7.544/2025 e fora das telas."""
    from app.paises import py
    assert paises.codigo("py") == "PY" and paises.regras_de("PY") is py
    assert (py.MOEDA, py.IDIOMA, py.FUSO) == ("PYG", "es", "America/Asuncion")
    assert py.SEMANA_LIMITE_MIN == 48 * 60 and py.semana_limite_min(date(2027, 1, 4)) == 2880
    assert py.JORNADA["noturna"] == (420, 2520) and py.JORNADA["mista"] == (450, 2700)
    assert py.NOTURNO == ("20:00", "06:00") and py.EXTRA_PCT == {"util": 50, "feriado": 100}
    f = dict(py.feriados(2027))
    assert len(f) == 13, sorted(f)
    assert f[date(2027, 5, 14)] == f[date(2027, 5, 15)] == "Independencia Nacional"
    assert f[date(2027, 3, 25)] == "Jueves Santo" and f[date(2027, 3, 26)] == "Viernes Santo"   # Páscoa 28/3
    assert f[date(2027, 6, 20)] == "Jura de la Constitución Nacional"
    assert date(2027, 4, 21) not in f                                   # Tiradentes é do Brasil
    assert py.calendario.movel(date(2027, 9, 29)) and not py.calendario.movel(date(2027, 5, 1))
    assert py.facultativos(2027) == []
    assert (date(2027, 6, 13), "Día del Padre") in py.comemorativas(2027)
    assert py.inicio_semana(None, date(2027, 1, 7)) == date(2027, 1, 4)
    # em preparo: fora das telas e sem apuração
    assert "PY" in paises.PAISES and "PY" not in paises.PAISES_ATIVOS
    try:
        py.apurar(None, None, None, None)
        raise AssertionError("o Paraguai não pode apurar antes da Fase 3")
    except NotImplementedError:
        pass
    assert py.menores.regra(None, None, date(2027, 1, 4)) == (None, "")
    assert py.salario_minimo.situacao(None, None, date(2027, 1, 4))["abaixo"] == []


def master_nao_oferece_paraguai():
    """Nenhuma empresa vai para o Paraguai pelo Master enquanto ele estiver em preparo."""
    texto = (RAIZ / "app" / "master.py").read_text(encoding="utf-8")
    assert "paises.PAISES)" not in texto and "in paises.PAISES " not in texto and "in paises.PAISES:" not in texto


def terceiro_pais_nao_cai_no_brasil():
    """Fase 2 do Paraguai: o que é só do Brasil pergunta "é Brasil?", nunca "não é EUA?"."""
    assert paises.e_brasil(Empresa(pais="BR")) and paises.e_brasil(Empresa(pais=None))
    assert not paises.e_brasil(Empresa(pais="PY")) and not paises.e_brasil(Empresa(pais="US"))
    assert paises.e_eua(Empresa(pais="US")) and not paises.e_eua(Empresa(pais="PY"))
    proibido = re.compile(r"""!=\s*["']US["']|["']US["']\s*!=""")
    achados = []
    for p in sorted((RAIZ / "app").rglob("*")):
        if p.suffix not in (".py", ".html") or "paises" in p.parts:
            continue
        for n, linha in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if proibido.search(linha):
                achados.append(f"{p.relative_to(RAIZ)}:{n}: {linha.strip()[:120]}")
    assert not achados, "use paises.e_brasil(e):\n" + "\n".join(achados)


def main():
    contrato()
    terceiro_pais_nao_cai_no_brasil()
    paraguai()
    master_nao_oferece_paraguai()
    codigo()
    brasil_igual_ao_antigo()
    cadastro_vira_brasil()
    telas_usam_a_camada()
    print("ok: camada de regras por país")


if __name__ == "__main__":
    main()
