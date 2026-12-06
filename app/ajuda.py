"""Botão de ajuda no canto das telas do gestor: um chat com o Claude que sabe em qual tela a pessoa está e explica
o passo a passo, com o mesmo guia do atendente do WhatsApp (guia_uso.py).

Regras:
- Só no painel da empresa (não no Master nem no app do funcionário) e só para empresas do Brasil, por enquanto.
- Aparece quando a chave do Claude está configurada no Master (a mesma do revisor e do chat do site).
- Não guarda a conversa: o navegador manda as últimas mensagens a cada pergunta.
- Não vê os dados da empresa e não altera nada. Se a pessoa contar um problema no sistema, abre um chamado:
  uma tarefa "Problema no sistema: <resumo>" no CRM do Master, no lead da empresa (criado se não houver).
"""
import logging
import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import db as banco
from . import paises, revisor
from .core import dentro_do_limite, exigir_csrf, gestor_logado, plataforma
from .db import Lead, LeadTarefa, Usuario, get_db

log = logging.getLogger("ajuda")
rota = APIRouter()
MAX_TURNOS = 12
MAX_TEXTO = 600

SISTEMA = """Você é o assistente de ajuda do {marca}, um sistema brasileiro de ponto eletrônico, escala e \
fechamento do mês. Você aparece num botão no canto das telas do painel do gestor e ajuda quem já usa o sistema.

Quem pergunta: {quem}.
Tela aberta agora: {tela}.

Como responder:
- Escreva no idioma da pessoa. Explique o passo a passo curto (até 5 passos ou 4 frases), dizendo o nome exato \
dos menus e botões. Se a pergunta for sobre a tela aberta, comece por ela.
- Use só os fatos abaixo. Se não souber, diga que não tem certeza e ofereça abrir um chamado para o time. \
Nunca invente botão, recurso, preço ou prazo.
- Você não vê os dados da empresa (pessoas, batidas, valores) e não altera nada no sistema. Não peça senha, \
CPF nem código.
- Não dê conselho jurídico. Em dúvida de lei trabalhista, explique o que o sistema faz e sugira confirmar com o \
contador.
- Fale só do {marca}. Pergunta sobre outro assunto: diga em uma frase que só ajuda com o sistema.
- Se a pessoa contar um problema no sistema (ponto que não registrou, valor ou hora errada, tela com erro), \
ou pedir para falar com uma pessoa, peça o mínimo para entender (qual tela, qual funcionário, qual dia). Quando \
já souber o suficiente, diga que vai abrir um chamado para o time e escreva na ÚLTIMA linha, sem comentar: \
#chamado RESUMO EM UMA FRASE. Essa linha não aparece para a pessoa.
- Sem markdown pesado: no máximo listas curtas com hífen.

{guia}
"""


def disponivel(u: Usuario | None, db: Session | None = None) -> bool:
    return bool(u and u.empresa and paises.e_brasil(u.empresa) and revisor.configurado(db))


def _limpo(t) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip()[:MAX_TEXTO]


def _historico(itens, texto: str) -> list[dict]:
    juntos: list[dict] = []
    for m in list(itens or [])[-MAX_TURNOS:]:
        if not isinstance(m, dict):
            continue
        papel = "user" if m.get("papel") == "eu" else "assistant"
        t = _limpo(m.get("texto"))
        if not t:
            continue
        if juntos and juntos[-1]["role"] == papel:
            juntos[-1]["content"] += "\n\n" + t
        else:
            juntos.append({"role": papel, "content": t})
    if juntos and juntos[-1]["role"] == "user":
        juntos[-1]["content"] += "\n\n" + texto
    else:
        juntos.append({"role": "user", "content": texto})
    while juntos and juntos[0]["role"] != "user":
        juntos.pop(0)
    return juntos


def _quem(u: Usuario) -> str:
    papel = "dono da conta" if u.dono else "gestor"
    plano = f", plano {u.empresa.plano.nome}" if u.empresa.plano else ""
    return f"{u.primeiro_nome}, {papel} da empresa {u.empresa.nome}{plano}"


def abrir_chamado(db: Session, u: Usuario, resumo: str, tela: str) -> None:
    """Tarefa no CRM do Master, no lead da empresa (criado se ainda não existir)."""
    from . import crm
    e = u.empresa
    ld = db.scalar(select(Lead).where(Lead.empresa_id == e.id).order_by(Lead.id).limit(1))
    if not ld:
        agora = banco.agora()
        ld = Lead(nome=u.nome or "", empresa_nome=e.nome, telefone=u.celular or "", email=u.email or "",
                  origem="suporte", etapa="cliente", empresa_id=e.id, pais="BR", criado_em=agora, atualizado_em=agora)
        db.add(ld)
        db.flush()
    db.add(LeadTarefa(lead_id=ld.id, dono_id=ld.dono_id, titulo=f"Problema no sistema: {resumo}"[:120],
                      quando=banco.agora(), criado_em=banco.agora()))
    crm.registrar(db, ld, f"Chamado aberto pelo botão de ajuda do painel por {u.nome} (tela: {tela}): {resumo}")
    ld.atualizado_em = banco.agora()


@rota.post("/painel/ajuda/mensagem", dependencies=[Depends(exigir_csrf)])
async def mensagem(request: Request, u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    try:
        corpo = await request.json()
    except ValueError:
        return JSONResponse({"erro": "Mensagem inválida."}, status_code=400)
    texto = _limpo(corpo.get("texto"))
    if not texto:
        return JSONResponse({"erro": "Escreva sua dúvida."}, status_code=400)
    if not disponivel(u, db):
        return JSONResponse({"erro": "A ajuda está fora do ar agora."}, status_code=503)
    if not dentro_do_limite(f"ajuda:{u.id}", 40, 3600):
        return JSONResponse({"erro": "Muitas perguntas seguidas. Tente de novo daqui a pouco."}, status_code=429)
    titulo = _limpo(corpo.get("titulo"))[:120]
    caminho = _limpo(corpo.get("caminho"))[:120]
    if not caminho.startswith("/painel") and not caminho.startswith("/conta"):
        caminho = "/painel"
    tela = f"{titulo or 'painel'} (endereço {caminho})"
    from . import vendedor
    from .guia_uso import GUIA
    sistema = (SISTEMA.replace("{marca}", plataforma()["nome"]).replace("{quem}", _quem(u))
               .replace("{tela}", tela).replace("{guia}", GUIA))
    resposta = ""
    try:
        import anthropic
        cli = anthropic.Anthropic(api_key=revisor.chave(db), timeout=40, max_retries=1)
        r = cli.messages.create(model=vendedor.MODELO, max_tokens=600, system=sistema,
                                messages=_historico(corpo.get("historico"), texto))
        resposta = "".join(b.text for b in r.content if getattr(b, "type", "") == "text").strip()
    except Exception as ex:
        log.warning("Ajuda do painel: erro no Claude: %s", ex)
    if not resposta:
        return {"resposta": "Não consegui responder agora. Tente de novo em instantes.", "chamado": False}
    chamado = False
    m = re.search(r"^\s*#chamado\s+(.+)$", resposta, re.M | re.I)
    if m:
        resumo = m.group(1).strip()[:160]
        resposta = (resposta[:m.start()] + resposta[m.end():]).strip()
        try:
            abrir_chamado(db, u, resumo, tela)
            db.commit()
            chamado = True
        except Exception as ex:
            db.rollback()
            log.warning("Ajuda do painel: não abriu o chamado: %s", ex)
    resposta = resposta.replace("**", "").strip()[:3000]
    return {"resposta": resposta, "chamado": chamado}
