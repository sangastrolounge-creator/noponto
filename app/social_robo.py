"""Robô no direct do Instagram e no Messenger: o mesmo assistente do WhatsApp (whatsapp_robo), respondendo as
mensagens que chegam pelo webhook da Meta (instagram.py) enquanto ninguém do time assumiu a conversa.

Regras:
- Liga e desliga em Master -> Rastreamento (Config "direct_robo"). Começa desligado.
- Envia pela API de mensagens da Meta com o token da página, só em variável de ambiente (.env do servidor):
    META_PAGE_TOKEN  token de acesso da página do Facebook ligada ao @data.worke, com as permissões
                     pages_messaging e instagram_manage_messages. Sem ele, usa META_IG_TOKEN.
- Responde só a última mensagem recebida e só dentro da janela de 24 horas da Meta.
- Para sozinho naquele lead quando alguém do time responde pelo Meta Business Suite (a Meta avisa a resposta
  como "eco"), quando a pessoa pede uma pessoa ([HUMANO]) ou depois de MAX_RESPOSTAS no dia. Na ficha do lead
  há o botão para devolver a conversa ao robô.
"""
import logging
import os
import time
from datetime import timedelta

import httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import db as banco
from .core import admin_logado, avisar, exigir_csrf, ir
from .db import Config, Lead, LeadAtividade, SessionLocal, Usuario, get_db

log = logging.getLogger("social_robo")
rota = APIRouter()
CHAVE = "direct_robo"
ENTRADA = ("instagram", "messenger")          # mensagens da pessoa
SAIDA = ("direct_robo", "direct_time")        # respostas do robô e do time (pelo Business Suite)
MAX_TURNOS = 16
MAX_RESPOSTAS = 25
TEXTO_MAX = 1000                              # limite do direct do Instagram
NOME_CANAL = {"instagram": "direct do Instagram", "messenger": "Messenger do Facebook"}

EXTRA = """

ATENÇÃO, você está respondendo no {canal} do {marca}, não no chat do site. Isso muda algumas regras:
- Na sua primeira resposta da conversa, apresente-se como o assistente virtual do {marca} e diga que pode \
chamar uma pessoa do time a qualquer momento. Não repita a apresentação depois.
- Não existem botões nem formulário. Se a pessoa preferir o WhatsApp, passe {zap}.
- Para o teste grátis, escreva [TESTE] sozinho no fim da mensagem: ele vira o link do cadastro.
- Se a pessoa pedir para falar com alguém, pedir uma demonstração, desconto especial ou plano sob medida, \
estiver pronta para fechar, ou reclamar, diga que vai chamar alguém do time agora e escreva [HUMANO] sozinho \
no fim da mensagem. Depois disso você não responde mais.
- [enviou um anexo] é foto, vídeo ou áudio que você não consegue abrir: peça com gentileza para a pessoa \
escrever o que precisa.
- Fale só do {marca} e de controle de ponto, escala e equipe. Pergunta sobre outro assunto: responda em \
uma frase que você só ajuda com o {marca} e volte ao assunto.
- Mensagens curtas, como no direct: até 3 frases, sem asteriscos.
- Quando souber o nome da empresa ou quantos funcionários ela tem, acrescente na ÚLTIMA linha, sem \
comentar: #dados empresa=NOME; funcionarios=NÚMERO (só o que souber). Essa linha não chega à pessoa.
"""

_enviados: dict[tuple[str, str], float] = {}   # (destinatário, texto) -> hora: reconhece o eco das nossas respostas


def ligado(db: Session) -> bool:
    c = db.get(Config, CHAVE)
    return bool(c and c.valor == "1")


def ligar(db: Session, sim: bool) -> None:
    c = db.get(Config, CHAVE) or Config(chave=CHAVE, valor="")
    c.valor = "1" if sim else ""
    db.merge(c)


def token() -> str:
    return (os.environ.get("META_PAGE_TOKEN", "") or os.environ.get("META_IG_TOKEN", "")).strip()


def envia() -> bool:
    return bool(token())


_pagina: dict = {}


def token_pagina() -> str:
    """Token da página, que é o que a Meta aceita para mandar mensagens. META_PAGE_TOKEN pode ser o token de um
    usuário do sistema: nesse caso pergunta à Meta o token da página (a de META_PAGE_ID, ou a primeira) e guarda
    por 1 hora. Se já for o token da página (ou do Instagram), usa como está."""
    tk = token()
    if not tk or tk.startswith("IG"):
        return tk
    agora = time.time()
    if _pagina.get("de") == tk and _pagina.get("ate", 0) > agora:
        return _pagina["token"]
    achado = tk
    try:
        r = httpx.get("https://graph.facebook.com/v21.0/me/accounts", timeout=10,
                      params={"fields": "id,access_token", "access_token": tk})
        paginas = (r.json() or {}).get("data") or [] if r.status_code == 200 else []
        quero = os.environ.get("META_PAGE_ID", "").strip()
        pg = next((p for p in paginas if str(p.get("id")) == quero), None) if quero else None
        pg = pg or (paginas[0] if paginas else None)
        if pg and pg.get("access_token"):
            achado = str(pg["access_token"])
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Robô do direct: não deu para buscar o token da página: %s", e)
    _pagina.update(de=tk, token=achado, ate=agora + 3600)
    return achado


def enviar(para: str, texto: str) -> tuple[str, str]:
    """Manda o texto no direct/Messenger. Devolve (id da mensagem, erro)."""
    tk = token_pagina()
    if not tk:
        return "", "sem token"
    base = "https://graph.instagram.com/v21.0" if tk.startswith("IG") else "https://graph.facebook.com/v21.0"
    texto = texto[:TEXTO_MAX]
    _enviados[(para, texto.strip())] = time.time()
    try:
        r = httpx.post(f"{base}/me/messages", params={"access_token": tk}, timeout=15,
                       json={"recipient": {"id": para}, "message": {"text": texto}, "messaging_type": "RESPONSE"})
        if r.status_code == 200:
            return str(r.json().get("message_id", "")), ""
        log.warning("Robô do direct: a Meta recusou o envio (HTTP %s): %s", r.status_code, r.text[:300])
        return "", f"HTTP {r.status_code}: {r.text[:200]}"
    except (httpx.HTTPError, ValueError) as e:
        return "", str(e)


def assumir_conversa(para: str) -> None:
    """Pega o controle da conversa (protocolo de passagem da Meta) quando ela está com a caixa de entrada da Meta."""
    tk = token_pagina()
    if not tk:
        return
    base = "https://graph.instagram.com/v21.0" if tk.startswith("IG") else "https://graph.facebook.com/v21.0"
    try:
        r = httpx.post(f"{base}/me/take_thread_control", params={"access_token": tk}, timeout=15,
                       json={"recipient": {"id": para}, "metadata": "robo do Data Worke"})
        if r.status_code != 200:
            log.warning("Robô do direct: não assumiu a conversa (HTTP %s): %s", r.status_code, r.text[:300])
    except httpx.HTTPError as e:
        log.warning("Robô do direct: erro ao assumir a conversa: %s", e)


def nosso_eco(para: str, texto: str) -> bool:
    """O eco é de uma resposta que o próprio robô acabou de mandar?"""
    agora = time.time()
    for k in [k for k, t in _enviados.items() if agora - t > 600]:
        _enviados.pop(k, None)
    return (para, texto.strip()) in _enviados


def _historico(ativ: list[LeadAtividade]) -> list[dict]:
    juntos: list[dict] = []
    for a in ativ:
        papel = "user" if a.tipo in ENTRADA else "assistant"
        if juntos and juntos[-1]["role"] == papel:
            juntos[-1]["content"] += "\n\n" + a.texto
        else:
            juntos.append({"role": papel, "content": a.texto})
    while juntos and juntos[0]["role"] != "user":
        juntos.pop(0)
    return juntos


def _extra(canal: str) -> str:
    from . import whatsapp
    from .core import plataforma
    p = plataforma()
    zap = whatsapp.numero_da_linha() or "".join(c for c in str(p.get("whatsapp") or "") if c.isdigit())
    zap = f"o WhatsApp wa.me/{zap if zap.startswith('55') else '55' + zap}" if zap else "o WhatsApp do site"
    return (EXTRA.replace("{canal}", NOME_CANAL.get(canal, "direct")).replace("{marca}", p["nome"])
            .replace("{zap}", zap))


def responder(lead_id: int, assumir: bool = False) -> None:
    """Responde a última mensagem do lead no direct/Messenger, se for a vez do robô. assumir: a mensagem veio
    "em espera" (a conversa está com a caixa de entrada da Meta); pega o controle antes de responder."""
    from . import whatsapp_robo
    with SessionLocal() as db:
        if not ligado(db) or not envia():
            return
        ld = db.get(Lead, lead_id)
        if not ld or ld.robo_pausado or not ld.instagram_id:
            return
        ativ = list(db.scalars(select(LeadAtividade).where(
            LeadAtividade.lead_id == lead_id, LeadAtividade.tipo.in_(ENTRADA + SAIDA))
            .order_by(LeadAtividade.criado_em.desc(), LeadAtividade.id.desc()).limit(MAX_TURNOS)))
        if not ativ or ativ[0].tipo not in ENTRADA:
            return   # já respondido (ou a última foi do time)
        agora = banco.agora()
        if ativ[0].criado_em < agora - timedelta(hours=23, minutes=30):
            return   # fora da janela de 24h da Meta
        feitas = db.scalar(select(func.count(LeadAtividade.id)).where(
            LeadAtividade.lead_id == lead_id, LeadAtividade.tipo == "direct_robo",
            LeadAtividade.criado_em >= agora - timedelta(hours=24))) or 0
        if feitas >= MAX_RESPOSTAS:
            whatsapp_robo.pausar(db, ld, "muitas mensagens no dia; passe para alguém do time")
            db.commit()
            return
        canal = ativ[0].tipo
        quem = whatsapp_robo.quem_e(db, ld, "") if ld.empresa_id else ""
        bruto = whatsapp_robo.perguntar(db, _historico(list(reversed(ativ))), quem, extra=_extra(canal))
        if not bruto:
            return   # sem Claude ou erro: fica para o time (o lead já está na fila)
        texto, humano, dados = whatsapp_robo.preparar(bruto, origem=canal)
        if dados.get("empresa") and not ld.empresa_nome:
            ld.empresa_nome = dados["empresa"]
        if dados.get("funcionarios") and not ld.funcionarios:
            ld.funcionarios = dados["funcionarios"]
        ultima = db.scalar(select(LeadAtividade.id).where(
            LeadAtividade.lead_id == lead_id, LeadAtividade.tipo.in_(ENTRADA + SAIDA))
            .order_by(LeadAtividade.criado_em.desc(), LeadAtividade.id.desc()).limit(1))
        if ultima != ativ[0].id:
            db.commit()
            return   # chegou mensagem nova enquanto o Claude pensava: a próxima chamada responde por tudo
        corpo = "\n\n".join(x for x in (texto, dados.get("link", "")) if x)
        if corpo and assumir:
            assumir_conversa(ld.instagram_id)
        if corpo:
            mid, erro = enviar(ld.instagram_id, corpo)
            if erro:
                log.warning("Robô do direct: envio recusado: %s", erro)
                db.commit()
                return
            db.add(LeadAtividade(lead_id=lead_id, tipo="direct_robo", texto=corpo[:TEXTO_MAX], ref=mid[:120],
                                 criado_em=banco.agora()))
        if humano:
            whatsapp_robo.pausar(db, ld, "a pessoa quer falar com alguém do time")
            db.flush()
            from .db import LeadTarefa
            onde = "Instagram" if canal == "instagram" else "Messenger"
            db.add(LeadTarefa(lead_id=ld.id, dono_id=ld.dono_id, titulo=f"Atender no {onde} (pediu uma pessoa)",
                              quando=banco.agora(), criado_em=banco.agora()))
        ld.atualizado_em = banco.agora()
        db.commit()


@rota.post("/master/rastreamento/direct-robo", dependencies=[Depends(exigir_csrf)])
async def ligar_tela(request: Request, u: Usuario = Depends(admin_logado), db: Session = Depends(get_db)):
    sim = (await request.form()).get("ligar") == "1"
    if sim and not envia():
        avisar(request, "Falta META_PAGE_TOKEN no .env do servidor.", "erro")
        return ir("/master/rastreamento")
    ligar(db, sim)
    db.commit()
    avisar(request, "Robô do Instagram e do Messenger ligado." if sim else "Robô do Instagram e do Messenger desligado.")
    return ir("/master/rastreamento")


@rota.post("/master/crm/{lid}/direct/robo", dependencies=[Depends(exigir_csrf)])
async def robo_do_lead(lid: int, request: Request, u: Usuario = Depends(admin_logado), db: Session = Depends(get_db)):
    """Pausa ou devolve a conversa do direct/Messenger para o robô (botão da ficha)."""
    from . import crm
    ld = crm._lead(db, u, lid)
    if not ld:
        return ir("/master/crm")
    sim = (await request.form()).get("ligar") == "1"
    if sim == ld.robo_pausado:
        ld.robo_pausado = not sim
        crm.registrar(db, ld, f"{u.nome} {'devolveu a conversa para o robô' if sim else 'pausou o robô'}.",
                      "sistema", u)
        db.commit()
    if sim:
        responder(ld.id)
    return ir(f"/master/crm/{lid}")
