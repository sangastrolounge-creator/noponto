"""Empresa de testes: um restaurante fictício "já funcionando", para testar o sistema como cliente.

- 20 colaboradores fictícios (nomes, funções, salários, fotos ilustradas em app/empresa_teste_fotos/), em
  5 setores, com escala 6x1 (administrativo de segunda a sexta), um bar com turno noturno.
- Ponto batido do primeiro dia do mês anterior até agora, com atrasos, horas extras, faltas, atestado e
  uma saída esquecida, sempre iguais (as variações saem de um sorteio com semente fixa).
- O mês anterior fechado (a maioria já assinou a folha); o mês atual em aberto.
- Criada pelo Master (Master -> Empresas -> Empresa de testes). O Master entra como suporte, ou gera senhas
  provisórias (mostradas só na tela) para o gestor e uma colaboradora entrarem pelo login normal, no celular
  ou no app. As senhas somem na restauração da madrugada.
- Pode ser mexida à vontade: toda madrugada (depois das 03:00 de Brasília) ela volta ao formato original,
  com as datas andando junto (o "mês anterior" é sempre o anterior ao de hoje). O Master também pode
  restaurar na hora.
- Nada sai para fora: sem e-mail de contador, sem e-mails de colaboradores e celulares com DDD 00.
"""
import hashlib
import logging
import random
import shutil
from datetime import date, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import db as banco
from . import regras
from .db import (Ausencia, Base, Batida, Config, DadosRH, Empresa, FuncaoUsuario, Plano, SessionLocal, Setor,
                 Turno, Usuario)

log = logging.getLogger("empresa_teste")
CHAVE_ID = "empresa_teste_id"
CHAVE_DIA = "empresa_teste_restaurada"
HORA_RESTAURAR = 3                 # a partir das 03:00 (horário da empresa)
from .paises.teste_dados import (ATESTADO_OBS, CIDADE, COLAB_ACESSO, CONTRATO, ENDERECO, EQUIPE, FALTA_NO_MES,  # noqa: E402
                                   FUSO, GESTOR_EMAIL, GESTOR_NOME, LAT, LNG, NACIONALIDADE, NOME, OBS,
                                   SEM_ASSINAR, SETORES)

FOTOS = Path(__file__).resolve().parent / "empresa_teste_fotos"

# ------------------------------------------------------------------ onde está
def empresa_id(db: Session | None = None) -> int | None:
    fechar = db is None
    db = db or SessionLocal()
    try:
        c = db.get(Config, CHAVE_ID)
        return int(c.valor) if c and (c.valor or "").isdigit() else None
    finally:
        if fechar:
            db.close()


def e_teste(e: Empresa | None) -> bool:
    return bool(e and e.id == empresa_id())


# ------------------------------------------------------------------ apagar
def _apagar(db: Session, eid: int) -> None:
    """Apaga tudo o que é da empresa (todas as tabelas com empresa_id, filhas antes das mães), as fotos e
    a própria empresa. Os leads do CRM ficam."""
    uids = list(db.scalars(select(Usuario.id).where(Usuario.empresa_id == eid)))
    for t in reversed(Base.metadata.sorted_tables):
        if t.name in ("crm_leads", "empresas"):
            continue
        if "empresa_id" in t.c:
            db.execute(t.delete().where(t.c.empresa_id == eid))
        elif "usuario_id" in t.c and uids:
            db.execute(t.delete().where(t.c.usuario_id.in_(uids)))
    db.execute(delete(Empresa).where(Empresa.id == eid))
    db.flush()
    for pasta in (banco.PASTA_DADOS / "perfis",):
        if pasta.exists():
            for f in pasta.glob(f"{eid}-*"):
                f.unlink(missing_ok=True)
    for pasta in (banco.PASTA_FOTOS / str(eid), banco.PASTA_DADOS / "anexos" / str(eid)):
        shutil.rmtree(pasta, ignore_errors=True)


# ------------------------------------------------------------------ criar
def _plano(db: Session) -> Plano | None:
    """O plano mais completo à venda no Brasil (para todas as telas aparecerem)."""
    melhor, nota = None, None
    for p in db.scalars(select(Plano).where(Plano.ativo.is_(True), Plano.pais == "BR")):
        if getattr(p, "empresa_id", None):
            continue
        if p.limite_funcionarios and p.limite_funcionarios < len(EQUIPE):
            continue
        n = (sum((p.com_pagamento, p.com_alertas, p.com_gps, p.com_foto, p.com_facial, p.com_cerca)),
             p.preco_centavos)
        if nota is None or n > nota:
            melhor, nota = p, n
    return melhor


def _hm(t: str) -> time:
    h, m = t.split(":")
    return time(int(h), int(m))


def _dias_de_trabalho(ini: date, fim: date, folgas: set[int]) -> list[date]:
    return [ini + timedelta(days=k) for k in range((fim - ini).days + 1)
            if (ini + timedelta(days=k)).weekday() not in folgas]


def criar(db: Session, eid: int | None = None, hoje_local: datetime | None = None,
          gestor_id: int | None = None) -> Empresa:
    """Cria a empresa de testes (com o id dado, para os links do Master continuarem valendo)."""
    agora = banco.agora()
    e = Empresa(nome=NOME, pais="BR", fuso=FUSO, lat=LAT, lng=LNG, raio_m=200,
                endereco=ENDERECO, controle="extra",
                isenta=True, ativo=True, segmento="restaurante", triagem_em=agora, abre="06:00", fecha="02:30",
                obs_master=OBS, criado_em=agora,
                uf="MA", porte="pequena", bloquear_fora=False)   # ponto aceito de qualquer lugar (fica marcado)
    if eid:
        e.id = eid
    p = _plano(db)
    if p:
        e.plano_id = p.id
    db.add(e)
    db.flush()
    agora_l = hoje_local or regras.para_local(e, agora)
    hoje = agora_l.date()
    ini_ant = (hoje.replace(day=1) - timedelta(days=1)).replace(day=1)
    fim_ant = hoje.replace(day=1) - timedelta(days=1)
    fim_escala = (hoje.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)   # fim do mês

    g = Usuario(empresa_id=e.id, nome=GESTOR_NOME, email=GESTOR_EMAIL, papel="gestor", dono=True,
                na_escala=False, guia_visto=True, termos_em=agora, termos_versao="teste", criado_em=agora)
    if gestor_id:
        g.id = gestor_id   # o Master que está dentro da empresa como suporte continua dentro
    db.add(g)
    setores = {}
    for nome in SETORES:
        s = Setor(empresa_id=e.id, nome=nome)
        db.add(s)
        db.flush()
        setores[nome] = s.id

    pessoas = []
    for i, (nome, funcao, setor, salario, casa, ini_h, fim_h, folgas, perfil, gorjeta) in enumerate(EQUIPE):
        admissao = hoje - timedelta(days=casa)
        u = Usuario(empresa_id=e.id, nome=nome, cargo=funcao, papel="funcionario", na_escala=True,
                    celular=f"00999{e.id % 1000:03d}{i + 1:03d}", salario_centavos=salario * 100,
                    gorjeta=gorjeta, classificacao="clt", data_admissao=admissao, ponto_desde=admissao,
                    setor_id=setores[setor], consentimento_em=agora, termos_em=agora, termos_versao="teste",
                    criado_em=agora)
        db.add(u)
        db.flush()
        db.add(FuncaoUsuario(empresa_id=e.id, usuario_id=u.id, nome=funcao, valor_centavos=salario * 100,
                             tipo="mensal", ordem=0))
        db.add(DadosRH(empresa_id=e.id, usuario_id=u.id, matricula=f"{1001 + i}", centro_custo=setor,
                       ctps_numero=f"{7000000 + i * 137:07d}", ctps_serie=f"{(i * 7) % 900 + 100:03d}",
                       ctps_uf="MA", cidade=CIDADE, uf="MA", nacionalidade=NACIONALIDADE,
                       tipo_contrato=CONTRATO))
        foto = FOTOS / f"{i + 1:02d}.png"
        if foto.exists():
            pasta = banco.PASTA_DADOS / "perfis"
            pasta.mkdir(parents=True, exist_ok=True)
            arq = f"{e.id}-{u.id}-{hashlib.sha256(f'{e.id}-{u.id}'.encode()).hexdigest()[:12]}.png"
            shutil.copyfile(foto, pasta / arq)
            u.foto_perfil = arq
        pessoas.append((u, ini_h, fim_h, folgas, perfil, admissao))

    for u, ini_h, fim_h, folgas, perfil, admissao in pessoas:
        _ponto(db, e, u, ini_h, fim_h, folgas, perfil, max(ini_ant, admissao), fim_escala, agora_l)

    db.flush()
    from . import paises
    f = paises.regras_de(e).fechar(db, e, ini_ant, fim_ant, GESTOR_NOME)
    db.flush()
    for linha in f.linhas:
        u = db.get(Usuario, linha.usuario_id)
        if u and u.nome not in SEM_ASSINAR:
            linha.aceite_em = datetime.combine(fim_ant + timedelta(days=3), time(14, 0))
    regras.registrar(db, e.id, GESTOR_NOME, "período fechado",
                     f"Ponto de {ini_ant:%d/%m/%Y} a {fim_ant:%d/%m/%Y} fechado, {len(f.linhas)} funcionário(s).")
    return e


def _ponto(db: Session, e: Empresa, u: Usuario, ini_h: str, fim_h: str, folgas: set[int], perfil: str,
           ini: date, fim_escala: date, agora_l: datetime) -> None:
    hoje = agora_l.date()
    noite = _hm(fim_h) < _hm(ini_h)
    # dias especiais do perfil
    dias_ant = _dias_de_trabalho(ini, hoje.replace(day=1) - timedelta(days=1), folgas)
    dias_mes = _dias_de_trabalho(hoje.replace(day=1), hoje - timedelta(days=1), folgas)
    faltas, atestado, esquecida = set(), set(), None
    if perfil == "falta":
        meio = [d for d in dias_ant if d.day >= 12]
        if meio:
            faltas.add(meio[0])
        if u.nome == FALTA_NO_MES and dias_mes:
            faltas.add(dias_mes[min(2, len(dias_mes) - 1)])
    if perfil == "atestado":
        meio = [d for d in dias_ant if d.day >= 17][:2]
        atestado = set(meio)
        if meio:
            db.add(Ausencia(empresa_id=e.id, usuario_id=u.id, tipo="atestado", inicio=meio[0], fim=meio[-1],
                            obs=ATESTADO_OBS, situacao="aprovado", criado_por=GESTOR_NOME))
    if perfil == "esquece" and dias_mes:
        esquecida = dias_mes[-1]

    d = ini
    while d <= fim_escala:
        folga = d.weekday() in folgas
        t = Turno(empresa_id=e.id, usuario_id=u.id, data=d, folga=folga,
                  inicio="" if folga else ini_h, fim="" if folga else fim_h, intervalo_min=0 if folga else 60)
        db.add(t)
        if folga or d in atestado or d in faltas or d > hoje:
            d += timedelta(days=1)
            continue
        db.flush()
        r = random.Random(f"{u.nome}-{d.isoformat()}")
        atraso = 0
        if perfil == "atrasa" and r.random() < 0.3:
            atraso = r.randint(12, 28)
        entra = r.randint(-6, 3) + atraso
        sai = r.randint(-2, 6)
        if perfil == "extra" and r.random() < 0.35:
            sai += r.randint(40, 85)
        pausa = 4 * 60 + r.randint(-10, 15)
        volta = pausa + 60 + r.randint(0, 6)    # intervalo de 1 hora, nunca menos
        base = datetime.combine(d, _hm(ini_h))
        fim_dt = datetime.combine(d + timedelta(days=1 if noite else 0), _hm(fim_h))
        marcas = [("entrada", base + timedelta(minutes=entra)),
                  ("saida", base + timedelta(minutes=pausa)),
                  ("entrada", base + timedelta(minutes=volta)),
                  ("saida", fim_dt + timedelta(minutes=sai))]
        if d == esquecida:
            marcas = marcas[:3]
        for k, (tipo, quando) in enumerate(marcas):
            if quando > agora_l:
                break
            db.add(Batida(empresa_id=e.id, usuario_id=u.id, tipo=tipo, momento=regras.para_utc(e, quando), dia=d,
                          lat=LAT + r.uniform(-0.0003, 0.0003), lng=LNG + r.uniform(-0.0003, 0.0003),
                          precisao_m=r.randint(6, 25), distancia_m=r.randint(3, 40), dentro=True, turno_id=t.id,
                          atraso_min=max(0, entra) if k == 0 and entra > (e.tolerancia_min or 10) else 0))
        d += timedelta(days=1)


# ------------------------------------------------------------------ restaurar
def restaurar(db: Session) -> Empresa:
    """Apaga e recria a empresa de testes (com o mesmo id). Cria se ainda não existir."""
    eid = empresa_id(db)
    gid = None
    if eid and db.get(Empresa, eid):
        gid = db.scalar(select(Usuario.id).where(Usuario.empresa_id == eid, Usuario.email == GESTOR_EMAIL))
        _apagar(db, eid)
        for obj in list(db.identity_map.values()):   # o que estava carregado da empresa apagada
            if (isinstance(obj, Empresa) and obj.id == eid) or getattr(obj, "empresa_id", None) == eid:
                db.expunge(obj)
    e = criar(db, eid, gestor_id=gid)
    c = db.get(Config, CHAVE_ID) or Config(chave=CHAVE_ID, valor="")
    c.valor = str(e.id)
    db.merge(c)
    d = db.get(Config, CHAVE_DIA) or Config(chave=CHAVE_DIA, valor="")
    d.valor = regras.para_local(e, banco.agora()).date().isoformat()
    db.merge(d)
    return e


def restaurar_se_preciso(agora_l: datetime | None = None) -> bool:
    """Chamado a cada minuto pelo agendador: restaura uma vez por dia, depois das 03:00."""
    with SessionLocal() as db:
        eid = empresa_id(db)
        if not eid:
            return False
        e = db.get(Empresa, eid)
        agora_l = agora_l or (regras.para_local(e, banco.agora()) if e else banco.agora() - timedelta(hours=3))
        c = db.get(Config, CHAVE_DIA)
        if agora_l.hour < HORA_RESTAURAR or (c and c.valor == agora_l.date().isoformat()):
            return False
        try:
            restaurar(db)
            db.commit()
            log.info("Empresa de testes restaurada.")
            return True
        except Exception:
            db.rollback()
            log.exception("Não deu para restaurar a empresa de testes")
            return False


# ------------------------------------------------------------------ Master
from fastapi import APIRouter, Depends, Request  # noqa: E402

import secrets  # noqa: E402

from .core import admin_logado, avisar, base_url, exigir_csrf, gerar_hash, ir, render  # noqa: E402
from .db import get_db  # noqa: E402

rota = APIRouter()


@rota.post("/master/empresa-teste", dependencies=[Depends(exigir_csrf)])
def master_restaurar(request: Request, u: Usuario = Depends(admin_logado), db: Session = Depends(get_db)):
    """Cria a empresa de testes, ou devolve ao formato original na hora."""
    if "suporte" not in u.areas_master:
        avisar(request, "Só quem tem acesso ao suporte pode mexer na empresa de testes.", "erro")
        return ir("/master")
    nova = not empresa_id(db)
    e = restaurar(db)
    regras.registrar(db, e.id, u.nome, "empresa de testes",
                     "Empresa de testes criada." if nova else "Empresa de testes restaurada ao formato original.")
    db.commit()
    avisar(request, "Empresa de testes criada: 20 colaboradores, mês anterior fechado e mês atual em aberto."
           if nova else "Empresa de testes de volta ao formato original.")
    return ir("/master")


@rota.post("/master/empresa-teste/senhas", dependencies=[Depends(exigir_csrf)])
def master_senhas(request: Request, u: Usuario = Depends(admin_logado), db: Session = Depends(get_db)):
    """Senhas provisórias do gestor e de uma colaboradora da empresa de testes (aparecem só nesta tela)."""
    eid = empresa_id(db)
    if "suporte" not in u.areas_master or not eid or not db.get(Empresa, eid):
        avisar(request, "Crie a empresa de testes antes de gerar as senhas.", "erro")
        return ir("/master")
    gestor = db.scalar(select(Usuario).where(Usuario.empresa_id == eid, Usuario.email == GESTOR_EMAIL))
    colab = db.scalar(select(Usuario).where(Usuario.empresa_id == eid, Usuario.nome == COLAB_ACESSO))
    if not gestor or not colab or not gestor.ativo or not colab.ativo:
        avisar(request, "Restaure a empresa de testes e tente de novo.", "erro")
        return ir("/master")
    senhas = {}
    for pessoa in (gestor, colab):
        s = secrets.token_urlsafe(9)
        pessoa.senha_hash = gerar_hash(s)
        pessoa.convite_token = None
        senhas[pessoa.id] = s
    regras.registrar(db, eid, u.nome, "empresa de testes", "Senhas provisórias de teste geradas pelo Master.")
    db.commit()
    return render(request, "master/empresa_teste_senhas.html", u=u, e=u.empresa, aba="master", sub="geral",
                  entrar_url=f"{base_url(request)}/entrar", gestor=gestor, colab=colab,
                  senha_gestor=senhas[gestor.id], senha_colab=senhas[colab.id])
