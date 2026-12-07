"""Ponto Workefood: o Data Worke vendido como módulo do Workefood (sistema de PDV da mesma dona).

A nuvem do Workefood (workefood-cloud) é quem vende e cobra. Ela fala com este app de servidor para
servidor, com um segredo em comum (WORKEFOOD_SEGREDO, o mesmo PONTO_SEGREDO do .env da nuvem):

- POST /integracao/workefood/conta   cria ou atualiza a empresa do cliente do Workefood (pelo id do
  tenant). Módulo ativo = empresa cortesia (nunca vence, sem cobrança aqui); módulo retirado = a
  empresa vence (o ponto da equipe continua, o gestor só vê o aviso para contratar no Workefood).
- POST /integracao/workefood/entrar  devolve um link de uso único (2 minutos) que abre o painel já
  logado como o dono da empresa. O link é aberto pelo desktop do Workefood ou pela área do cliente.
- GET  /integracao/workefood/sso/<token>  o link acima.

Cada chamada leva o cabeçalho X-Workefood-Assinatura: t=<unix>,v1=<hex do HMAC-SHA256 de "<t>.<corpo>">
e vale por 5 minutos. Sem WORKEFOOD_SEGREDO as rotas respondem 404.

Marca: as empresas ficam ligadas ao parceiro de marca própria do domínio WORKEFOOD_DOMINIO (ex.:
ponto.workefood.com.br), criado sozinho com o nome "Ponto Workefood" e a cor do Workefood. O logo
se envia no Master, em Parceiros. O app funciona com um processo só (ver README), por isso os links
de uso único ficam na memória.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from . import db as banco
from . import parceiros
from .core import entrar_sessao, gerar_hash, ir, log, situacao, templates
from .db import Empresa, Parceiro, SessionLocal, Usuario

rota = APIRouter()

JANELA_S = 300          # tolerância do relógio entre a nuvem e este app
LINK_S = 120            # validade do link de entrada
MARCA_NOME = "Ponto Workefood"
MARCA_COR = "#F58634"
TENANT = re.compile(r"^[0-9a-fA-F-]{8,40}$")
_links: dict[str, tuple[int, float]] = {}     # token -> (empresa_id, expira)


def segredo() -> str:
    return os.environ.get("WORKEFOOD_SEGREDO", "").strip()


def dominio() -> str:
    return os.environ.get("WORKEFOOD_DOMINIO", "").strip().lower()


def no_dominio(request: Request) -> bool:
    """O acesso veio pelo endereço do Ponto Workefood (ex.: ponto.workefood.com.br)."""
    d = dominio()
    h = (request.headers.get("host") or "").split(":")[0].strip().lower()
    return bool(d) and h.removeprefix("www.") == d


def ligado() -> bool:
    return len(segredo()) >= 32


def da_workefood(e: Empresa | None) -> bool:
    return bool(e and e.workefood_tenant)


def url_cliente() -> str:
    """Onde o cliente contrata ou renova o módulo (área do cliente do Workefood)."""
    return os.environ.get("WORKEFOOD_URL_CLIENTE", "https://workefood.com.br/cliente").strip()


def url_entrar_cliente() -> str:
    """Botão "Entrar com a conta Workefood": a área do cliente abre o ponto sozinha depois do login."""
    return url_cliente().rstrip("/") + "/?abrir=ponto"


def url_site() -> str:
    """Site do Workefood (cabeçalho da entrada do Ponto): a área do cliente sem o "/cliente"."""
    u = url_cliente().rstrip("/")
    return u[:-len("/cliente")] if u.endswith("/cliente") else u


templates.env.globals["workefood_entrar_url"] = url_entrar_cliente
templates.env.globals["workefood_site"] = url_site
templates.env.globals["workefood_cliente"] = url_cliente


def assinatura(corpo: bytes, t: int | None = None, chave: str | None = None) -> str:
    t = int(time.time()) if t is None else t
    mac = hmac.new((chave or segredo()).encode(), f"{t}.".encode() + corpo, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def _conferir(cabecalho: str, corpo: bytes) -> bool:
    partes = dict(p.split("=", 1) for p in cabecalho.replace(" ", "").split(",") if "=" in p)
    try:
        t = int(partes.get("t", ""))
    except ValueError:
        return False
    if abs(time.time() - t) > JANELA_S:
        return False
    esperado = assinatura(corpo, t).split("v1=", 1)[1]
    return hmac.compare_digest(esperado, partes.get("v1", ""))


async def _entrada(request: Request) -> dict | JSONResponse:
    if not ligado():
        return JSONResponse({"erro": "nao_encontrado"}, status_code=404)
    corpo = await request.body()
    if len(corpo) > 20_000 or not _conferir(request.headers.get("x-workefood-assinatura", ""), corpo):
        return JSONResponse({"erro": "assinatura_invalida"}, status_code=401)
    try:
        dados = json.loads(corpo or b"{}")
    except ValueError:
        return JSONResponse({"erro": "json_invalido"}, status_code=400)
    if not isinstance(dados, dict):
        return JSONResponse({"erro": "json_invalido"}, status_code=400)
    tenant = str(dados.get("tenant") or "").lower()
    if not TENANT.match(tenant):
        return JSONResponse({"erro": "tenant_invalido"}, status_code=400)
    dados["tenant"] = tenant
    return dados


def _texto(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def parceiro_workefood(db, avisar: bool = True) -> Parceiro | None:
    """Parceiro de marca própria do Ponto Workefood (criado na primeira vez, se houver domínio)."""
    d = dominio()
    if not d:
        return None
    par = db.scalar(select(Parceiro).where(Parceiro.dominio == d))
    if par:
        return par
    par = Parceiro(nome="Workefood", escritorio="Workefood", email=f"integracao@{d}",
                   codigo=secrets.token_hex(5), marca_liberada=True, marca_nome=MARCA_NOME,
                   marca_cor=MARCA_COR, dominio=d, aceite_em=banco.agora())
    db.add(par)
    db.flush()
    if avisar:
        parceiros.marcas_mudaram()
    return par


def _dono(db, e: Empresa) -> Usuario | None:
    return db.scalar(select(Usuario).where(
        Usuario.empresa_id == e.id, Usuario.papel == "gestor", Usuario.ativo.is_(True))
        .order_by(Usuario.dono.desc(), Usuario.id).limit(1).execution_options(alcance_livre=True))


def aplicar_situacao(e: Empresa, ativo: bool) -> None:
    """Módulo ativo: cortesia. Retirado: vence agora (passa a carência e o gestor vê o aviso)."""
    if ativo:
        e.isenta, e.teste_ate = True, None
    elif e.isenta or e.workefood_ativo:
        e.isenta, e.teste_ate = False, None
        e.pago_ate = banco.agora() - timedelta(minutes=1)
    e.workefood_ativo = ativo


@rota.post("/integracao/workefood/conta")
async def conta(request: Request):
    d = await _entrada(request)
    if isinstance(d, JSONResponse):
        return d
    nome = _texto(d.get("empresa"), 120)
    responsavel = _texto(d.get("responsavel"), 120) or nome
    email = _texto(d.get("email"), 200).lower()
    ativo = bool(d.get("ativo"))
    with SessionLocal() as db:
        e = db.scalar(select(Empresa).where(Empresa.workefood_tenant == d["tenant"]))
        novo = e is None
        if novo:
            if not ativo:      # módulo retirado de quem nunca abriu o ponto: nada a fazer
                return {"ok": True, "criada": False, "situacao": None}
            if not nome:
                return JSONResponse({"erro": "empresa_obrigatoria"}, status_code=400)
            par = parceiro_workefood(db)
            # O Ponto Workefood é só do Brasil (leis, feriados e folha brasileiros).
            e = Empresa(nome=nome, pais="BR", workefood_tenant=d["tenant"], parceiro_id=par.id if par else None,
                        cpf_cnpj=re.sub(r"\D", "", str(d.get("cpf_cnpj") or ""))[:20])
            db.add(e)
            db.flush()
            # O e-mail só entra se ainda for livre aqui (ex.: a pessoa já tem uma conta própria no Data
            # Worke); sem ele, a entrada é sempre pelo Workefood.
            livre = bool(email) and not db.scalar(select(Usuario.id).where(Usuario.email == email)
                                                  .execution_options(alcance_livre=True))
            db.add(Usuario(empresa_id=e.id, nome=responsavel, email=email if livre else None,
                           senha_hash=gerar_hash(secrets.token_urlsafe(24)), papel="gestor",
                           na_escala=False, dono=True, termos_em=banco.agora(), termos_versao="workefood"))
        elif nome and nome != e.nome:
            e.nome = nome
        aplicar_situacao(e, ativo)
        db.commit()
        log.info("workefood: empresa %s (%s) %s, módulo %s", e.id, d["tenant"],
                 "criada" if novo else "atualizada", "ativo" if ativo else "retirado")
        return {"ok": True, "criada": novo, "empresaId": e.id, "situacao": situacao(e)}


@rota.post("/integracao/workefood/entrar")
async def entrar(request: Request):
    d = await _entrada(request)
    if isinstance(d, JSONResponse):
        return d
    with SessionLocal() as db:
        e = db.scalar(select(Empresa).where(Empresa.workefood_tenant == d["tenant"]))
        if not e:
            return JSONResponse({"erro": "sem_conta"}, status_code=404)
        if not e.ativo or not _dono(db, e):
            return JSONResponse({"erro": "conta_bloqueada"}, status_code=409)
        agora = time.time()
        for t in [t for t, (_, ate) in _links.items() if ate < agora]:
            _links.pop(t, None)
        token = secrets.token_urlsafe(32)
        _links[token] = (e.id, agora + LINK_S)
        base = os.environ.get("WORKEFOOD_URL", "").rstrip("/") or (f"https://{dominio()}" if dominio() else
                                                                     os.environ.get("PUBLIC_URL", "").rstrip("/"))
        return {"url": f"{base}/integracao/workefood/sso/{token}", "expiraEm": int(agora + LINK_S)}


@rota.get("/integracao/workefood/sso/{token}")
def sso(request: Request, token: str):
    item = _links.pop(token, None) if ligado() else None
    if not item or item[1] < time.time():
        return ir("/entrar")
    with SessionLocal() as db:
        e = db.get(Empresa, item[0])
        u = _dono(db, e) if e and e.ativo else None
        if not u:
            return ir("/entrar")
        request.session.clear()
        entrar_sessao(request, u)
        return ir("/painel")
