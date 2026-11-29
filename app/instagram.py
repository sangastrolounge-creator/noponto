"""Direct do Instagram -> CRM (Fase 3).

A Meta avisa cada mensagem nova do direct do @data.worke neste endereço (webhook). Para cada mensagem recebida:
acha ou cria o lead (origem Instagram, sem dono, na fila), guarda o @ de quem mandou e registra o texto no
histórico. Também recebe o Messenger da página (lead de origem Facebook). Com o robô ligado em Master ->
Rastreamento, o assistente responde (social_robo.py); senão, a resposta fica com o time e o Meta Business Suite.

Configuração, só em variáveis de ambiente (arquivo .env do servidor, nunca no código):
  META_APP_SECRET    chave secreta do app (Meta for Developers -> Configurações do app -> Básico).
                     Confere a assinatura X-Hub-Signature-256 de cada aviso; sem ela o endereço recusa tudo.
  META_VERIFY_TOKEN  palavra combinada que você inventa e cola também no painel da Meta ao ligar o webhook.
                     Sem as duas, usa WA_APP_SECRET e WA_VERIFY_TOKEN (o mesmo app do WhatsApp).
  META_IG_TOKEN      (opcional) token de acesso do Instagram/página, para buscar o @ e o nome de quem escreveu.
                     Sem ele o lead é criado com o número interno do remetente e você completa o @ na ficha.

LGPD: guarda só o @, o nome público, o número interno do remetente e o texto. O lead nasce com
autorizou=False (não autorizou contato fora do Instagram).
"""
import hashlib
import hmac
import json
import logging
import os

import httpx
from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import select

from . import db as banco
from .db import Lead, LeadAtividade, SessionLocal

log = logging.getLogger("instagram")
rota = APIRouter()
TEXTO_MAX = 2000


def _segredo() -> str:
    """A chave secreta do app; é a mesma do WhatsApp quando os dois usam o mesmo app da Meta."""
    return (os.environ.get("META_APP_SECRET", "") or os.environ.get("WA_APP_SECRET", "")).strip()


def _verificacao() -> str:
    return (os.environ.get("META_VERIFY_TOKEN", "") or os.environ.get("WA_VERIFY_TOKEN", "")).strip()


def ligado() -> bool:
    return bool(_segredo() and _verificacao())


def assinatura_ok(corpo: bytes, cabecalho: str) -> bool:
    """Confere o X-Hub-Signature-256 (HMAC-SHA256 do corpo com a chave secreta do app)."""
    segredo = _segredo()
    if not segredo or not cabecalho.startswith("sha256="):
        return False
    esperado = hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, cabecalho.removeprefix("sha256="))


@rota.get("/webhooks/instagram")
def verificar(request: Request):
    """A Meta chama uma vez ao ligar o webhook: devolvemos o desafio se a palavra combinada bater."""
    q = request.query_params
    token = _verificacao()
    if token and q.get("hub.mode") == "subscribe" and hmac.compare_digest(q.get("hub.verify_token", ""), token):
        return PlainTextResponse(q.get("hub.challenge", ""))
    return Response(status_code=403)


@rota.post("/webhooks/instagram")
async def receber(request: Request, tarefas: BackgroundTasks):
    corpo = await request.body()
    if not assinatura_ok(corpo, request.headers.get("x-hub-signature-256", "")):
        return Response(status_code=403)
    try:
        dados = json.loads(corpo or b"{}")
    except ValueError:
        return Response(status_code=400)
    msgs = mensagens(dados)
    if msgs:
        tarefas.add_task(processar, msgs)   # responde já; a Meta reenvia se demorar
    return PlainTextResponse("EVENT_RECEIVED")


def mensagens(dados: dict) -> list[dict]:
    """As mensagens com texto: as recebidas e os ecos das respostas da própria conta (do robô ou do time,
    pelo Meta Business Suite). Ignora leituras, reações e mensagens apagadas."""
    saida = []
    if not isinstance(dados, dict) or dados.get("object") not in ("instagram", "page"):
        return saida
    canal = "instagram" if dados.get("object") == "instagram" else "messenger"
    for ent in dados.get("entry") or []:
        conta = str(ent.get("id", ""))
        log.warning("Webhook %s: %s", canal, ", ".join(f"{k}={len(v) if isinstance(v, list) else 1}"
                                                     for k, v in ent.items() if k not in ("id", "time")) or "vazio")
        # "standby": a conversa está com outro app (a caixa de entrada da Meta, depois de uma automação dela)
        eventos = [(ev, False) for ev in ent.get("messaging") or []] + [(ev, True) for ev in ent.get("standby") or []]
        for ev, espera in eventos:
            msg = ev.get("message") or {}
            remetente = str((ev.get("sender") or {}).get("id", ""))
            destino = str((ev.get("recipient") or {}).get("id", ""))
            eco = bool(msg.get("is_echo")) or (remetente == conta and bool(conta))
            pessoa = destino if eco else remetente
            if not msg or msg.get("is_deleted") or not pessoa or pessoa == conta:
                continue
            texto = (msg.get("text") or "").strip()
            if not texto and msg.get("attachments"):
                texto = "[enviou um anexo]"
            if texto:
                saida.append({"de": pessoa[:40], "mid": str(msg.get("mid", ""))[:120], "texto": texto[:TEXTO_MAX],
                              "canal": canal, "eco": eco, "espera": espera})
    return saida


def perfil(igsid: str) -> dict:
    """@ e nome público de quem escreveu (precisa do META_IG_TOKEN). Em erro, devolve {}."""
    token = os.environ.get("META_IG_TOKEN", "").strip()
    if not token:
        from . import social_robo
        token = social_robo.token_pagina()   # o token da página também lê o perfil de quem escreveu no direct
    if not token:
        return {}
    base = "https://graph.instagram.com/v21.0" if token.startswith("IG") else "https://graph.facebook.com/v21.0"
    try:
        r = httpx.get(f"{base}/{igsid}", params={"fields": "username,name", "access_token": token}, timeout=10)
        if r.status_code == 200:
            d = r.json()
            return {"username": str(d.get("username") or ""), "name": str(d.get("name") or "")}
        log.warning("Instagram: perfil %s não veio (HTTP %s)", igsid, r.status_code)
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Instagram: erro ao buscar o perfil: %s", e)
    return {}


def perfil_messenger(psid: str) -> dict:
    """Nome de quem escreveu no Messenger (precisa do META_PAGE_TOKEN). Em erro, devolve {}."""
    from . import social_robo
    token = social_robo.token_pagina()
    if not token or token.startswith("IG"):
        return {}
    try:
        r = httpx.get(f"https://graph.facebook.com/v21.0/{psid}", params={"fields": "name", "access_token": token},
                      timeout=10)
        if r.status_code == 200:
            return {"username": "", "name": str(r.json().get("name") or "")}
        log.warning("Messenger: perfil %s não veio (HTTP %s)", psid, r.status_code)
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Messenger: erro ao buscar o perfil: %s", e)
    return {}


def _eco(db, m: dict) -> None:
    """Resposta da própria conta. Se não foi o robô, foi alguém do time pelo Meta Business Suite: entra no
    histórico e o robô para naquela conversa. Eco de quem ainda não é lead (o direct da automação ESCALA) é
    ignorado."""
    from . import social_robo, whatsapp_robo
    ld = db.scalar(select(Lead).where(Lead.instagram_id == m["de"]))
    if ld is None or social_robo.nosso_eco(m["de"], m["texto"]):
        return
    db.add(LeadAtividade(lead_id=ld.id, tipo="direct_time", texto=m["texto"], ref=m["mid"], criado_em=banco.agora()))
    ld.atualizado_em = banco.agora()
    if social_robo.ligado(db):
        whatsapp_robo.pausar(db, ld, "alguém do time respondeu pelo Meta Business Suite")


def processar(msgs: list[dict]) -> None:
    from . import crm, social_robo
    agora = banco.agora()
    responder = []
    with SessionLocal() as db:
        for m in msgs:
            if m["mid"] and db.scalar(select(LeadAtividade.id).where(LeadAtividade.ref == m["mid"])):
                continue   # a Meta reenviou o mesmo aviso (ou é o eco de uma resposta já registrada)
            if m.get("eco"):
                _eco(db, m)
                continue
            insta = m.get("canal", "instagram") == "instagram"
            ld = db.scalar(select(Lead).where(Lead.instagram_id == m["de"]))
            novo = ld is None
            if novo:
                p = perfil(m["de"]) if insta else perfil_messenger(m["de"])
                ig = crm.arroba(p.get("username", ""))
                ld = crm._achar(db, instagram=ig) if ig else None
                if ld is None:
                    sem = "Instagram (sem @)" if insta else "Messenger (sem nome)"
                    ld = Lead(origem="instagram" if insta else "facebook", etapa="novo", dono_id=None,
                              autorizou=False, nome=(p.get("name") or (f"@{ig}" if ig else sem))[:80],
                              instagram=ig, criado_em=agora, atualizado_em=agora)
                    db.add(ld)
                else:
                    novo = False
                ld.instagram_id = m["de"]
                db.flush()
                if novo:
                    if not insta:
                        crm.registrar(db, ld, "Chegou pelo Messenger do Facebook.")
                    else:
                        crm.registrar(db, ld, "Chegou pelo direct do Instagram." if ig else
                                      "Chegou pelo direct do Instagram. Complete o @ na ficha.")
                    crm.retorno_24h(db, ld, "Instagram" if insta else "Messenger")
            db.add(LeadAtividade(lead_id=ld.id, tipo="instagram" if insta else "messenger", texto=m["texto"],
                                 ref=m["mid"], criado_em=agora))
            ld.atualizado_em = agora
            if ld.id not in [x for x, _ in responder]:
                responder.append((ld.id, bool(m.get("espera"))))
        db.commit()
        if not social_robo.ligado(db):
            responder = []
    for lid, espera in responder:
        social_robo.responder(lid, assumir=espera)
