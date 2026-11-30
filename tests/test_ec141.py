"""EC 141/2026 (fim da 6x1): limite da semana e divisor pela data, hora extra acima do limite da
semana a partir de 16/12/2026 e mínimo por hora. Rodar da raiz: python tests/test_ec141.py"""
import os
import re
import sys
import tempfile
import types
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as N

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
tmp = tempfile.mkdtemp()
os.environ.update({"DATABASE_URL": f"sqlite:///{tmp}/teste.db".replace("\\", "/"),
                   "SECRET_KEY": "teste", "IDIOMA_PADRAO": "pt", "SEM_AGENDADOR": "1"})
for k in ("ANTHROPIC_API_KEY", "ADMIN_EMAIL"):
    os.environ.pop(k, None)
sys.modules["anthropic"] = types.SimpleNamespace(Anthropic=lambda **kw: None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import apuracao, calculo_folha, conformidade, ec141, paises, regras  # noqa: E402
from app import salario_minimo as sm  # noqa: E402
from app.db import Batida, Empresa, FuncaoUsuario, SessionLocal, Turno, Usuario  # noqa: E402
from app.main import app  # noqa: E402


def csrf(cli, caminho):
    return re.search(r'name="csrf" value="([^"]+)"', cli.get(caminho).text).group(1)


def regras_por_data():
    assert ec141.limite_dia(date(2026, 12, 15)) == 44 * 60
    assert ec141.limite_dia(date(2026, 12, 16)) == 42 * 60
    assert ec141.limite_dia(date(2027, 12, 15)) == 42 * 60
    assert ec141.limite_dia(date(2027, 12, 16)) == 40 * 60
    assert [ec141.divisor(d) for d in (date(2026, 11, 29), date(2026, 12, 16), date(2027, 12, 16))] == [220, 210, 200]
    # a semana da mudança (segunda 14/12): 2 dias de 44 h e 5 de 42 h = 42h34
    assert ec141.limite_da_semana(date(2026, 12, 14)) == 2554
    assert ec141.limite_da_semana(date(2026, 11, 23)) == 2640
    assert ec141.limite_da_semana(date(2026, 12, 21)) == 2520
    # divisor do valor da hora: jornada cheia acompanha a data; jornada menor fica como está (art. 4º)
    assert ec141.jornada_efetiva(220, date(2026, 12, 1)) == 220
    assert ec141.jornada_efetiva(220, date(2026, 12, 31)) == 210
    assert ec141.jornada_efetiva(None, date(2028, 1, 1)) == 200
    assert ec141.jornada_efetiva(180, date(2026, 12, 31)) == 180
    # camada do país: Brasil pela data, EUA sempre 40 h
    assert paises.regras_de("BR").semana_limite_min(date(2026, 12, 23)) == 2520
    assert paises.regras_de("BR").semana_limite_min(date(2026, 11, 25)) == 2640
    assert paises.regras_de("US").semana_limite_min(date(2026, 12, 23)) == 2400
    # mínimo: a hora sobe com o divisor; quem tem 180 h tem o mínimo proporcional à jornada cheia
    e = N(minimo_proprio_centavos=0)
    assert sm.minimo(e, date(2026, 11, 19))["hora"] == 737
    m = sm.minimo(e, date(2026, 12, 20))
    assert m["hora"] == round(162100 / 210)
    assert sm.proporcional(m, 180, date(2026, 12, 20)) == round(162100 * 180 / 210)
    assert sm.proporcional(m, 220, date(2026, 12, 20)) == 162100
    # alerta da folha: R$ 1.621 em 220 h ainda é o mínimo depois de 16/12 (jornada cheia de 210 h)
    calc = {"liquido": 1}
    assert not calculo_folha.alertas(calc, 162100, 210, 31, {"salario_minimo": 162100}, padrao=210)
    assert calculo_folha.alertas(calc, 120000, 180, 31, {"salario_minimo": 162100}, padrao=210)


def semana(db, e, u, segunda, folga_domingo=True, ate=6):
    """Turnos de 7h20 de segunda a sábado (44 h) com as batidas certinhas."""
    for i in range(7):
        d = segunda + timedelta(days=i)
        if i == 6 and folga_domingo:
            db.add(Turno(empresa_id=e.id, usuario_id=u.id, data=d, folga=True))
            continue
        if i >= ate:
            continue
        db.add(Turno(empresa_id=e.id, usuario_id=u.id, data=d, inicio="08:00", fim="15:20"))
        ent = datetime(d.year, d.month, d.day, 11, 0)
        db.add(Batida(empresa_id=e.id, usuario_id=u.id, tipo="entrada", momento=ent, dia=d))
        db.add(Batida(empresa_id=e.id, usuario_id=u.id, tipo="saida", momento=ent + timedelta(minutes=440), dia=d))


def apuracao_semanal():
    g = TestClient(app, follow_redirects=False)
    g.post("/cadastro", data={"csrf": csrf(g, "/cadastro"), "aceito": "1", "empresa": "Mercado Sol", "nome": "Gil",
                              "email": "gil@sol.com", "senha": "segredo1"})
    g.post("/painel/equipe", data={"csrf": csrf(g, "/painel/equipe"), "nome": "Ana Souza", "celular": "98999990001"})
    g.post("/painel/equipe", data={"csrf": csrf(g, "/painel/equipe"), "nome": "Bia Reis", "celular": "98999990002"})
    # o relógio vai para janeiro de 2027, para as semanas de dezembro já terem passado
    regras.hoje = lambda e=None: date(2027, 1, 10)
    regras.agora_local = lambda e=None: datetime(2027, 1, 10, 12, 0)
    with SessionLocal() as db:
        e = db.scalar(select(Empresa).where(Empresa.nome == "Mercado Sol"))
        e.tolerancia_dia_min = 5
        ana = db.scalar(select(Usuario).where(Usuario.nome == "Ana Souza"))
        for seg in (date(2026, 11, 23), date(2026, 12, 14), date(2026, 12, 21)):
            semana(db, e, ana, seg)
        db.commit()

        def extra(ini, fim):
            r = [x for x in apuracao.apurar(db, e, ini, fim) if x["u"].id == ana.id][0]
            return r["extra_normal"], {x["dia"]: x for x in r["dias"]}

        # antes da EC 141: 44 h na semana não é extra (nada muda)
        ex, dias = extra(date(2026, 11, 23), date(2026, 11, 29))
        assert ex == 0, ex
        # semana da mudança: limite de 42h34 -> 1h26 de extra, no domingo
        ex, dias = extra(date(2026, 12, 14), date(2026, 12, 20))
        assert ex == 2640 - 2554 == 86, ex
        assert dias[date(2026, 12, 20)]["extra"] == 86
        assert any("na semana (EC 141)" in o for o in dias[date(2026, 12, 20)]["obs"])
        # semana inteira na regra nova: 44 h - 42 h = 2 h de extra
        ex, _ = extra(date(2026, 12, 21), date(2026, 12, 27))
        assert ex == 120, ex
        # o período começa no meio da semana: os dias de antes contam para o limite
        ex, _ = extra(date(2026, 12, 24), date(2026, 12, 31))
        assert ex == 120, ex
        # a semana termina depois do fim do período: espera o domingo (entra no período seguinte)
        ex, _ = extra(date(2026, 12, 1), date(2026, 12, 26))
        assert ex == 86, ex
        # mês de dezembro inteiro: as duas semanas que terminam nele
        ex, _ = extra(date(2026, 12, 1), date(2026, 12, 31))
        assert ex == 86 + 120, ex
        # prestador PJ fica de fora
        ana.classificacao = "pj"
        db.commit()
        ex, _ = extra(date(2026, 12, 21), date(2026, 12, 27))
        assert ex == 0, ex


def relogio(d):
    regras.hoje = lambda e=None: d
    regras.agora_local = lambda e=None: datetime(d.year, d.month, d.day, 12, 0)


def central():
    with SessionLocal() as db:
        e = db.scalar(select(Empresa).where(Empresa.nome == "Mercado Sol"))
        gil = db.scalar(select(Usuario).where(Usuario.email == "gil@sol.com"))
        bia = db.scalar(select(Usuario).where(Usuario.nome == "Bia Reis"))
        db.add(FuncaoUsuario(empresa_id=e.id, usuario_id=bia.id, nome="Caixa", tipo="hora", valor_centavos=1000))
        for i in range(6):   # 6 dias de trabalho na semana de 07/12 e na de 21/12
            for seg in (date(2026, 12, 7), date(2026, 12, 21)):
                db.add(Turno(empresa_id=e.id, usuario_id=bia.id, data=seg + timedelta(days=i), inicio="08:00", fim="15:00"))
        db.add(Turno(empresa_id=e.id, usuario_id=bia.id, data=date(2026, 12, 28), inicio="08:00", fim="17:00"))  # 9 h
        db.commit()

        def itens():
            return {i["chave"]: i for i in conformidade.verificar(db, e, gil)["itens"]}

        # 01/12: ainda antes da EC 141 -> avisos de preparo
        relogio(date(2026, 12, 1))
        it = itens()
        assert it["folgas"]["situacao"] == "atencao" and "ajuste antes" in it["folgas"]["resumo"], it["folgas"]
        assert "Bia Reis, semana de 07/12: 6 dias de trabalho" in it["folgas"]["detalhes"]
        assert it["horistas"]["situacao"] == "atencao" and "4,8%" in it["horistas"]["resumo"], it["horistas"]
        assert it["horistas"]["detalhes"] == ["Bia Reis, Caixa: R$ 10,00 → R$ 10,48 por hora"], it["horistas"]
        assert "dia" not in it
        # 21/12: já na regra nova -> problema (sem norma coletiva)
        relogio(date(2026, 12, 21))
        it = itens()
        assert it["folgas"]["situacao"] == "problema", it["folgas"]
        assert it["dia"]["situacao"] == "problema" and "Bia Reis, 28/12: 9h00 (máximo 8h24)" in it["dia"]["detalhes"]
        assert "horistas" not in it
        # com convenção ou acordo coletivo: só atenção
        e.norma_coletiva = True
        db.commit()
        it = itens()
        assert it["folgas"]["situacao"] == "atencao" and it["dia"]["situacao"] == "atencao"

        # domingo: escalada nos 3 últimos domingos; 12x36 e tempo parcial: só informação
        for d in (date(2026, 12, 20), date(2026, 12, 27), date(2027, 1, 3)):
            db.add(Turno(empresa_id=e.id, usuario_id=bia.id, data=d, inicio="08:00", fim="14:00"))
        db.add(Turno(empresa_id=e.id, usuario_id=bia.id, data=date(2026, 12, 30), inicio="07:00", fim="19:00"))
        bia.jornada_mensal = 150
        db.commit()
        it = itens()
        assert it["domingo"]["situacao"] == "atencao" and it["domingo"]["detalhes"] == ["Bia Reis"], it["domingo"]
        assert it["12x36"]["situacao"] == "info" and it["parcial"]["detalhes"] == ["Bia Reis"]

        # art. 8º: fora do controle de jornada só com salário de 2,5 vezes o teto do INSS
        bia.classificacao, bia.salario_centavos = "art8", 1500000
        db.commit()
        it = itens()
        assert it["art8"]["situacao"] == "problema" and it["art8"]["detalhes"] == ["Bia Reis: R$ 15.000,00"], it["art8"]
        assert "dia" not in it                       # sem limite do dia para quem está fora do controle
        assert it["folgas"]["situacao"] == "atencao"   # as 2 folgas continuam valendo
        bia.salario_centavos = 2500000
        db.commit()
        assert itens()["art8"]["situacao"] == "ok"
        # e não tem falta nem extra: dias de escala sem batida não viram falta
        r = [x for x in apuracao.apurar(db, e, date(2026, 12, 21), date(2026, 12, 27)) if x["u"].id == bia.id][0]
        assert r["faltas"] == 0 and r["extra_normal"] == 0 and r["debito"] == 0, (r["faltas"], r["extra_normal"])


def empresa_de_teste():
    """A empresa de testes já segue a EC 141: 5x2 e 8h24 por dia."""
    from app.paises import teste_dados
    for nome, _f, _s, _sal, _c, ini, fim, folgas, _p, _g in teste_dados.EQUIPE:
        t = N(folga=False, inicio=ini, fim=fim, intervalo_min=60, data=date(2026, 12, 21))
        assert len(folgas) == 2 and regras.minutos_turno(t) == 504, (nome, ini, fim, folgas)


def main():
    empresa_de_teste()
    regras_por_data()
    apuracao_semanal()
    central()
    print("ok: EC 141 (limite da semana e divisor pela data)")


if __name__ == "__main__":
    main()
