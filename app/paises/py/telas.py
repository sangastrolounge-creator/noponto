"""Telas do Paraguai: a página do mês (planilha do REOP, motivos das horas extras, férias e aguinaldo)
e a empresa de teste criada pelo Master.

O país segue fora do cadastro e da troca de país no Master (paises.EM_PREPARO): a única empresa do
Paraguai é a de teste, até a liberação para clientes."""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import db as banco
from ... import regras
from ...core import admin_logado, avisar, exigir_csrf, gestor_logado, ir, render
from ...db import Config, Empresa, Feriado, MotivoExtra, Turno, Usuario, get_db
from . import calendario, ferias
from .reop import mes_de

rota = APIRouter()
CSRF = [Depends(exigir_csrf)]
CHAVE_TESTE = "paraguai_teste_id"
NOME_TESTE = "Bodega de Prueba (Paraguai)"


def _so_paraguai(u: Usuario) -> Empresa:
    if (u.empresa.pais or "BR") != "PY":
        raise HTTPException(404)
    return u.empresa


def motivos(db: Session, e: Empresa, ini: date, fim: date) -> dict:
    return {(m.usuario_id, m.dia): m for m in db.scalars(select(MotivoExtra).where(
        MotivoExtra.empresa_id == e.id, MotivoExtra.dia.between(ini, fim)))}


@rota.get("/painel/paraguai")
def pagina(request: Request, mes: str = "", u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = _so_paraguai(u)
    from . import apurar
    hoje = regras.hoje(e)
    ini, fim = mes_de(mes or f"{hoje:%Y-%m}", hoje)
    mot = motivos(db, e, ini, fim)
    extras = []
    for r in apurar(db, e, ini, fim):
        for d in r["dias"]:
            if d["extra"] or d["extra_especial"]:
                extras.append({"u": r["u"], "dia": d["dia"], "extra": d["extra"], "especial": d["extra_especial"],
                               "tipo": d["tipo"], "motivo": mot.get((r["u"].id, d["dia"])),
                               "recorrente": r["extra_recorrente"]})
    extras.sort(key=lambda x: (x["dia"], x["u"].nome.lower()), reverse=True)
    meses = [(hoje.replace(day=1) - timedelta(days=31 * i)).replace(day=1) for i in range(6)]
    return render(request, "py_mes.html", u=u, e=e, ini=ini, fim=fim, extras=extras,
                  sem_motivo=sum(1 for x in extras if not x["motivo"]), meses=meses,
                  ferias=ferias.situacao(db, e, hoje), fmt=regras.fmt_min)


@rota.post("/painel/paraguai/motivo", dependencies=CSRF)
def salvar_motivo(request: Request, usuario_id: int = Form(...), dia: str = Form(...), texto: str = Form(""),
                  mes: str = Form(""), u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = _so_paraguai(u)
    alvo = db.get(Usuario, usuario_id)
    try:
        d = date.fromisoformat(dia)
    except ValueError:
        d = None
    if not alvo or alvo.empresa_id != e.id or not d:
        raise HTTPException(404)
    m = db.scalar(select(MotivoExtra).where(MotivoExtra.usuario_id == alvo.id, MotivoExtra.dia == d))
    texto = texto.strip()[:200]
    if not texto:
        if m:
            db.delete(m)
    elif m:
        m.texto, m.por, m.em = texto, u.nome[:120], banco.agora()
    else:
        db.add(MotivoExtra(empresa_id=e.id, usuario_id=alvo.id, dia=d, texto=texto, por=u.nome[:120]))
    regras.registrar(db, e.id, u.nome, "hora extra", f"{alvo.nome}, {d:%d/%m/%Y}: {texto or 'motivo apagado'}")
    db.commit()
    avisar(request, "Motivo salvo." if texto else "Motivo apagado.")
    return ir(f"/painel/paraguai?mes={mes}#extras")


# ------------------------------------------------------------------ empresa de teste (Master)
def empresa_teste_id(db: Session) -> int | None:
    c = db.get(Config, CHAVE_TESTE)
    return int(c.valor) if c and (c.valor or "").isdigit() else None


def criar_teste(db: Session) -> Empresa:
    """Uma bodega em Assunção com gestor e três funcionários, escala de segunda a sábado neste mês."""
    agora = banco.agora()
    e = Empresa(nome=NOME_TESTE, pais="PY", fuso="America/Asuncion", isenta=True, ativo=True, criado_em=agora,
                segmento="restaurante", triagem_em=agora, bloquear_fora=False, lat=-25.2822, lng=-57.6351,
                raio_m=200, obs_master="Empresa de teste do Paraguai (não é cliente).")
    db.add(e)
    db.flush()
    db.add(Usuario(empresa_id=e.id, nome="Gestor de Prueba", email=f"gestor.py{e.id}@teste.invalid", papel="gestor",
                   dono=True, na_escala=False, guia_visto=True, termos_em=agora, termos_versao="teste",
                   criado_em=agora))
    hoje = regras.hoje(e)
    for nome, adm, sal, h in (("Ana Benítez", date(2019, 5, 2), 2900000, "07:00"),
                              ("Carlos Giménez", date(2023, 2, 1), 3100000, "14:00"),
                              ("Lucía Ortiz", date(2015, 8, 17), 3400000, "22:00")):
        f = Usuario(empresa_id=e.id, nome=nome, papel="funcionario", na_escala=True, data_admissao=adm,
                    salario_centavos=sal * 100, criado_em=agora)
        db.add(f)
        db.flush()
        d = hoje.replace(day=1)
        while d.month == hoje.month:
            if d.weekday() < 6:
                fim_h = f"{(int(h[:2]) + 8) % 24:02d}:00"
                db.add(Turno(empresa_id=e.id, usuario_id=f.id, data=d, inicio=h, fim=fim_h))
            d += timedelta(days=1)
    for d, nome in calendario.feriados_nacionais(hoje.year):
        db.add(Feriado(empresa_id=e.id, data=d, nome=nome))
    db.merge(Config(chave=CHAVE_TESTE, valor=str(e.id)))
    return e


@rota.post("/master/paraguai-teste", dependencies=CSRF)
def master_criar_teste(request: Request, u: Usuario = Depends(admin_logado), db: Session = Depends(get_db)):
    eid = empresa_teste_id(db)
    if eid and db.get(Empresa, eid):
        avisar(request, "A empresa de teste do Paraguai já existe.")
        return ir(f"/master/empresas/{eid}")
    e = criar_teste(db)
    regras.registrar(db, e.id, u.nome, "empresa", "Empresa de teste do Paraguai criada pelo Master.")
    db.commit()
    avisar(request, "Empresa de teste do Paraguai criada. Entre nela pelo botão Entrar no painel.")
    return ir(f"/master/empresas/{e.id}")
