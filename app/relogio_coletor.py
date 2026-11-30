"""Coleta automática das marcações de um relógio de ponto físico (Control iD iDClass) pela rede.

O Data Worke roda na internet e não enxerga a rede interna da loja, então quem busca as marcações
é um programa pequeno (coletor) instalado num computador da empresa, na mesma rede do relógio:
- a cada 15 minutos ele entra no relógio (API oficial do iDClass, HTTPS na porta 443), pede o AFD
  desde a data que o Data Worke indicar e manda o arquivo para cá;
- aqui o AFD passa pela mesma leitura da importação manual (relogio_afd): acha cada pessoa pelo CPF
  ou PIS da ficha, pula repetidas e dias de período fechado;
- se o gestor quiser, o coletor também cadastra no relógio (nome e CPF) quem está na equipe e falta
  lá. Nunca apaga nem altera ninguém no relógio.

O coletor se identifica com um código próprio (Authorization: Bearer ...), guardado só como hash.
A senha do relógio fica no computador da empresa (criptografada pelo Windows) e nunca vem para cá."""
import base64
import binascii
import io
import re
import secrets
import zipfile
from datetime import date, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import paises, regras, relogio_afd
from . import db as banco
from .core import avisar, base_url, da_empresa, exigir_csrf, gestor_logado, ir, pode_usar
from .db import DadosRH, RelogioColetor, Usuario, get_db

rota = APIRouter()
CSRF = [Depends(exigir_csrf)]

PASTA_PROGRAMA = Path(__file__).resolve().parent / "coletor"
VERSAO = "1.0"
MAX_COLETORES = 5
VALIDADE_DOWNLOAD = timedelta(minutes=30)
PARADO_DEPOIS = timedelta(hours=1)      # sem contato há mais que isso: a tela avisa
JANELA = 62                             # dias para trás que o coletor pode mandar


def novo_codigo() -> str:
    return "dwc_" + secrets.token_urlsafe(32)


def do_codigo(db: Session, request: Request) -> RelogioColetor | None:
    cab = request.headers.get("authorization", "")
    if not cab.lower().startswith("bearer "):
        return None
    c = db.scalar(select(RelogioColetor).where(
        RelogioColetor.token_hash == regras.hash_aparelho(cab[7:].strip())))
    return c if c and c.empresa.ativo and pode_usar(c.empresa) else None


def _negado() -> JSONResponse:
    return JSONResponse({"erro": "Código do coletor inválido ou removido. Gere um novo no Data Worke."}, 401)


def situacao(c: RelogioColetor) -> str:
    """"aguardando" (nunca falou), "erro", "parado" (sem contato) ou "ok"."""
    if not c.visto_em:
        return "aguardando"
    if banco.agora() - c.visto_em > PARADO_DEPOIS:
        return "parado"
    return "erro" if c.erro else "ok"


def desde(db: Session, c: RelogioColetor) -> date:
    """A partir de que dia o coletor deve mandar o AFD. Sempre com folga: as repetidas são puladas,
    e quem ganhou CPF na ficha há pouco tem as marcações da semana aproveitadas."""
    e = c.empresa
    hoje = regras.hoje(e)
    if c.coleta_em:
        d = min(hoje - timedelta(days=7), regras.para_local(e, c.coleta_em).date() - timedelta(days=1))
    else:
        d = paises.regras_de(e).periodo_aberto(db, e)[0]
    return max(d, hoje - timedelta(days=JANELA))


# ============================================================ API do coletor (sem login)
@rota.get("/api/relogio/v1/estado")
def api_estado(request: Request, db: Session = Depends(get_db)):
    c = do_codigo(db, request)
    if not c:
        return _negado()
    c.visto_em = banco.agora()
    db.commit()
    return {"empresa": c.empresa.nome, "coletor": c.nome, "desde": desde(db, c).isoformat(),
            "enviar_equipe": c.enviar_equipe, "versao_atual": VERSAO}


@rota.post("/api/relogio/v1/afd")
async def api_afd(request: Request, db: Session = Depends(get_db)):
    c = do_codigo(db, request)
    if not c:
        return _negado()
    try:
        corpo = await request.json()
        dados = base64.b64decode(corpo.get("afd_b64") or "", validate=True)
    except (ValueError, binascii.Error, AttributeError):
        return JSONResponse({"erro": "Envio inválido."}, 400)
    if len(dados) > relogio_afd.MAX_BYTES:
        return JSONResponse({"erro": "AFD grande demais."}, 413)
    e = c.empresa
    c.visto_em = banco.agora()
    c.serie = str(corpo.get("serie") or c.serie)[:40]
    c.versao = str(corpo.get("versao") or c.versao)[:20]
    leitura = relogio_afd.ler(dados)
    hoje = regras.hoje(e)
    plano = relogio_afd.analisar(db, e, leitura, hoje - timedelta(days=JANELA), hoje)
    n = relogio_afd.importar(db, e, plano["entram"]) if plano["entram"] else 0
    if leitura.marcas:
        c.ultimo_nsr = max(c.ultimo_nsr, max(int(m.nsr) for m in leitura.marcas))
    c.importadas += n
    c.coleta_em, c.erro = banco.agora(), ""
    c.sem_cadastro = "; ".join(f"{t.upper()} {i} ({q})" for (t, i), q in plano["sem_cadastro"][:8])[:300]
    if n:
        regras.registrar(db, e.id, f"Coletor {c.nome}", "relógio de ponto",
                         f"{n} marcação(ões) do relógio recebida(s) pela coleta automática.")
    db.commit()
    return {"importadas": n, "repetidas": plano["repetidas"], "fechado": plano["fechado"],
            "sem_cadastro": len(plano["sem_cadastro"]), "marcacoes_no_arquivo": len(leitura.marcas)}


@rota.post("/api/relogio/v1/erro")
async def api_erro(request: Request, db: Session = Depends(get_db)):
    c = do_codigo(db, request)
    if not c:
        return _negado()
    try:
        corpo = await request.json()
    except ValueError:
        corpo = {}
    c.visto_em = banco.agora()
    c.erro = str(corpo.get("erro") or "Erro sem descrição.")[:300]
    c.versao = str(corpo.get("versao") or c.versao)[:20]
    db.commit()
    return {"ok": True}


@rota.get("/api/relogio/v1/equipe")
def api_equipe(request: Request, db: Session = Depends(get_db)):
    """Quem o coletor pode cadastrar no relógio: equipe ativa com CPF (ou PIS) na ficha."""
    c = do_codigo(db, request)
    if not c:
        return _negado()
    if not c.enviar_equipe:
        return {"pessoas": []}
    pessoas = []
    for rh, u in db.execute(select(DadosRH, Usuario).join(Usuario, Usuario.id == DadosRH.usuario_id).where(
            DadosRH.empresa_id == c.empresa_id, Usuario.ativo.is_(True)).order_by(Usuario.nome)):
        cpf, pis = re.sub(r"\D", "", rh.cpf or ""), re.sub(r"\D", "", rh.pis or "")
        if len(cpf) == 11 or len(pis) == 11:
            pessoas.append({"nome": u.nome[:52], "cpf": cpf if len(cpf) == 11 else "",
                            "pis": pis if len(pis) == 11 else ""})
    return {"pessoas": pessoas}


# ============================================================ painel do gestor
def coletores_da(db: Session, empresa_id: int) -> list[RelogioColetor]:
    return list(db.scalars(select(RelogioColetor).where(RelogioColetor.empresa_id == empresa_id)
                           .order_by(RelogioColetor.id)))


def _guardar_novo(request: Request, c: RelogioColetor, token: str) -> None:
    request.session["coletor_novo"] = {"id": c.id, "token": token,
                                       "ate": (banco.agora() + VALIDADE_DOWNLOAD).isoformat()}


def novo_da_sessao(request: Request) -> dict | None:
    n = request.session.get("coletor_novo")
    if not n:
        return None
    from datetime import datetime
    try:
        if datetime.fromisoformat(n["ate"]) < banco.agora():
            request.session.pop("coletor_novo", None)
            return None
    except (KeyError, ValueError):
        return None
    return n


@rota.post("/painel/ponto/relogio/coletores", dependencies=CSRF)
def coletor_novo(request: Request, nome: str = Form(""), u: Usuario = Depends(gestor_logado),
                 db: Session = Depends(get_db)):
    nome = nome.strip()[:80] or "Relógio da loja"
    n = db.scalar(select(func.count()).select_from(RelogioColetor).where(
        RelogioColetor.empresa_id == u.empresa_id)) or 0
    if n >= MAX_COLETORES:
        avisar(request, f"Você pode ter até {MAX_COLETORES} coletores. Remova um antes.", "erro")
        return ir("/painel/ponto/relogio#coleta")
    token = novo_codigo()
    c = RelogioColetor(empresa_id=u.empresa_id, nome=nome, token_hash=regras.hash_aparelho(token),
                       criado_em=banco.agora())
    db.add(c)
    db.flush()
    _guardar_novo(request, c, token)
    regras.registrar(db, u.empresa_id, u.nome, "coletor do relógio criado", nome + ".")
    db.commit()
    return ir("/painel/ponto/relogio#coleta")


@rota.post("/painel/ponto/relogio/coletores/{cid}", dependencies=CSRF)
def coletor_editar(request: Request, cid: int, acao: str = Form(...), u: Usuario = Depends(gestor_logado),
                   db: Session = Depends(get_db)):
    c = da_empresa(db, RelogioColetor, cid, u)
    if acao == "remover":
        db.delete(c)
        regras.registrar(db, u.empresa_id, u.nome, "coletor do relógio removido", c.nome + ".")
        avisar(request, "Coletor removido. O programa naquele computador parou de enviar.")
    elif acao == "novo_codigo":
        token = novo_codigo()
        c.token_hash = regras.hash_aparelho(token)
        _guardar_novo(request, c, token)
        regras.registrar(db, u.empresa_id, u.nome, "coletor do relógio: novo instalador", c.nome + ".")
        avisar(request, "Novo instalador gerado. O código antigo parou de valer: instale de novo no computador.")
    elif acao in ("equipe_ligar", "equipe_desligar"):
        c.enviar_equipe = acao == "equipe_ligar"
        regras.registrar(db, u.empresa_id, u.nome, "coletor do relógio",
                         f"{c.nome}: cadastrar a equipe no relógio {'ligado' if c.enviar_equipe else 'desligado'}.")
        avisar(request, "Na próxima coleta, quem está na equipe com CPF e falta no relógio é cadastrado lá. "
                        "A digital de cada um continua sendo cadastrada no próprio relógio."
               if c.enviar_equipe else "O coletor não vai mais cadastrar pessoas no relógio.")
    db.commit()
    return ir("/painel/ponto/relogio#coleta")


@rota.get("/painel/ponto/relogio/coletores/{cid}/instalador.zip")
def coletor_instalador(request: Request, cid: int, u: Usuario = Depends(gestor_logado),
                       db: Session = Depends(get_db)):
    c = da_empresa(db, RelogioColetor, cid, u)
    n = novo_da_sessao(request)
    if not n or n.get("id") != c.id:
        avisar(request, "O instalador só pode ser baixado logo depois de gerado. Clique em “Gerar novo "
                        "instalador”.", "erro")
        return ir("/painel/ponto/relogio#coleta")
    buf = io.BytesIO()
    config = ('{\r\n  "servidor": "%s",\r\n  "codigo": "%s",\r\n  "nome": "%s"\r\n}\r\n'
              % (base_url(request), n["token"], c.nome.replace("\\", "").replace('"', "'")))
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for arq in sorted(PASTA_PROGRAMA.iterdir()):
            if arq.is_file():
                z.write(arq, f"ColetorDataWorke/{arq.name}")
        z.writestr("ColetorDataWorke/config.inicial.json", config)
    regras.registrar(db, u.empresa_id, u.nome, "coletor do relógio: instalador baixado", c.nome + ".")
    db.commit()
    return Response(buf.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="ColetorDataWorke.zip"', "Cache-Control": "no-store"})
