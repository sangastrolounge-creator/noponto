"""Aviso perto da hora extra (regra brasileira: a hora extra é o que passa da jornada do dia).

Enquanto a pessoa trabalha, o sistema compara o que ela já trabalhou hoje com a jornada prevista
na escala do dia (turno menos intervalo) e avisa o gestor:
1. quando faltam X minutos para acabar a jornada (empresas.aviso_extra_min);
2. quando ela passa da jornada mais a tolerância do dia e entra em hora extra;
3. quando passa de 2 horas extras no dia, o limite da CLT (art. 59).
Um aviso de cada tipo por pessoa por dia. Não vale para PJ nem para quem está sem escala no dia
(dia sem escala já gera o aviso "sem escala").

Hora extra só com autorização (empresas.extra_so_autorizada): quando a jornada acaba, o app avisa
o funcionário para bater a saída; o gestor autoriza a extra ou pede para encerrar. A extra sem
autorização fica em Problemas de ponto: o gestor paga, ou deixa parte fora da extra como tempo
particular (CLT, art. 4º, §2º), com o motivo. A marcação nunca muda (Portaria 671)."""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import regras
from . import db as banco
from .db import Alerta, Batida, Empresa, ExtraDecisao, Turno, Usuario

LIMITE_DIA_MIN = 120   # CLT art. 59: até 2 horas extras por dia


def _fmt(m: int) -> str:
    return regras.fmt_min(max(0, m))


def decisao(db: Session, usuario_id: int, dia) -> ExtraDecisao | None:
    """A última decisão do gestor sobre a hora extra da pessoa no dia."""
    return db.scalar(select(ExtraDecisao).where(ExtraDecisao.usuario_id == usuario_id, ExtraDecisao.dia == dia)
                     .order_by(ExtraDecisao.id.desc()).limit(1))


def jornada_de_hoje(db: Session, e: Empresa, u: Usuario, cache: dict | None = None) -> dict | None:
    """Para quem está com o ponto aberto: quanto já trabalhou no dia e quanto previa a escala.
    Dia de Folga prevê zero (todo o tempo é extra); sem escala devolve None (tem aviso próprio)."""
    from .custos import minutos_trabalhados
    aberta = regras.ponto_aberto(db, u)
    if aberta is None or (u.classificacao or "clt") == "pj":
        return None
    dia = aberta.dia
    t = db.scalar(select(Turno).where(Turno.usuario_id == u.id, Turno.data == dia))
    if not t:
        return None
    cache = {} if cache is None else cache
    if dia not in cache:
        cache[dia] = minutos_trabalhados(db, e, dia)
    m = cache[dia].get(u.id, 0)
    previsto = 0 if t.folga else regras.minutos_turno(t)
    return dict(u=u, dia=dia, turno=t, minutos=m, previsto=previsto, extra=m - previsto,
                decisao=decisao(db, u.id, dia))


def em_extra_agora(db: Session, e: Empresa) -> list[dict]:
    """Quem está trabalhando agora além da jornada do dia (passou da tolerância)."""
    agora = banco.agora()
    uids = set(db.scalars(select(Batida.usuario_id).where(
        Batida.empresa_id == e.id, Batida.tipo == "entrada", regras.VALIDA,
        Batida.momento >= agora - timedelta(hours=18))))
    cache: dict = {}
    lista = []
    for u in db.scalars(select(Usuario).where(Usuario.id.in_(uids)).order_by(Usuario.nome)):
        j = jornada_de_hoje(db, e, u, cache)
        if j and j["extra"] > (e.tolerancia_dia_min or 0):
            lista.append(j)
    return lista


def verificar(db: Session) -> list[Alerta]:
    """Chamado a cada minuto. Devolve os alertas novos (o agendador manda o aviso)."""
    from .core import alertas_liberados
    from .custos import minutos_trabalhados
    novos: list[Alerta] = []
    agora = banco.agora()
    for e in db.scalars(select(Empresa).where(Empresa.ativo.is_(True))):
        if not alertas_liberados(e):
            continue
        abertas = {b.usuario_id: b for b in db.scalars(select(Batida).where(
            Batida.empresa_id == e.id, Batida.tipo == "entrada", regras.VALIDA,
            Batida.momento >= agora - timedelta(hours=18)))}
        if not abertas:
            continue
        cache: dict = {}
        for uid in abertas:
            u = db.get(Usuario, uid)
            if not u or (u.classificacao or "clt") == "pj":
                continue
            aberta = regras.ponto_aberto(db, u)
            if aberta is None:
                continue
            dia = aberta.dia
            t = db.scalar(select(Turno).where(Turno.usuario_id == uid, Turno.data == dia))
            if not t or t.folga:
                continue
            if dia not in cache:
                cache[dia] = minutos_trabalhados(db, e, dia)
            m = cache[dia].get(uid, 0)
            previsto = regras.minutos_turno(t)
            if not previsto:
                continue
            desde = agora - timedelta(hours=20)
            ja = {a.tipo for a in db.scalars(select(Alerta).where(
                Alerta.usuario_id == uid, Alerta.tipo.in_(("perto_extra", "hora_extra", "limite_extra")),
                Alerta.criado_em >= desde))}
            novo = None
            if m > previsto + LIMITE_DIA_MIN and "limite_extra" not in ja:
                novo = ("limite_extra", f"{u.nome} já fez {_fmt(m - previsto)} de hora extra hoje: "
                                        "a CLT permite até 2 horas por dia.")
            elif m > previsto + (e.tolerancia_dia_min or 0) and not ja & {"hora_extra", "limite_extra"}:
                novo = ("hora_extra", f"{u.nome} passou da jornada de hoje ({_fmt(previsto)}) e está em hora extra.")
                if e.extra_so_autorizada and not decisao(db, uid, dia):
                    novo = ("hora_extra", f"{u.nome} passou da jornada de hoje ({_fmt(previsto)}) sem hora extra "
                                          "autorizada. Autorize ou peça para encerrar em Problemas de ponto.")
            elif (e.aviso_extra_min and previsto - e.aviso_extra_min <= m <= previsto
                  and not ja):
                novo = ("perto_extra", f"{u.nome} está com {_fmt(m)} hoje: a jornada termina daqui a "
                                       f"{_fmt(previsto - m)}. Depois disso é hora extra.")
            if novo:
                a = Alerta(empresa_id=e.id, usuario_id=uid, tipo=novo[0], criado_em=agora,
                           texto=novo[1], turno_id=t.id)
                db.add(a)
                novos.append(a)
    if novos:
        db.commit()
    return novos
