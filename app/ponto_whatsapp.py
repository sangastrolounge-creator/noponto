"""Ponto pelo WhatsApp: o funcionário manda "ponto" para o WhatsApp da plataforma, toca em "Enviar
localização" e a entrada ou saída é registrada com a localização conferida, como no app.

Regras:
- Só para empresas do Brasil que ligaram em Configurações -> Confiança no ponto, e cujo plano inclui o ponto
  pelo celular com GPS.
- Quem é quem: o número do WhatsApp tem de ser o celular cadastrado do funcionário (ativo, na escala). O
  número do WhatsApp faz o papel do "aparelho autorizado" (a Meta confere o chip).
- A localização tem de ser a atual (pelo botão do pedido, sem nome de lugar escolhido no mapa) e recente.
- Empresa que exige foto ou usa o reconhecimento facial: o ponto continua só pelo app (avisa a pessoa).
- Pedido de ponto vale 10 minutos. Mensagem de quem não é funcionário, ou de empresa sem o recurso, segue
  para o atendimento normal (robô de vendas e CRM).
"""
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import db as banco
from . import paises, regras
from .db import Config, Usuario

log = logging.getLogger("ponto_whatsapp")
PEDIDO_MIN = 10            # quanto tempo vale o "ponto" até chegar a localização
LOCAL_MAX_S = 180          # localização com mais de 3 minutos não vale
PALAVRAS = {"ponto", "bater ponto", "bater o ponto", "registrar ponto", "marcar ponto", "entrada", "saida",
            "cheguei", "sai", "sair", "inicio", "fim", "intervalo", "volta", "voltei"}


def _sem_acento(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z ]", "", t.lower()).strip()


def pede_ponto(texto: str) -> bool:
    t = re.sub(r"\s+", " ", _sem_acento(texto))
    return t in PALAVRAS or t.startswith("bater ponto") or t.startswith("ponto ")


def funcionario(db: Session, wa: str) -> Usuario | None:
    """O funcionário dono deste número, se a empresa dele usa o ponto pelo WhatsApp."""
    from .core import gps_liberado
    from .whatsapp import telefone_do_wa
    tel = telefone_do_wa(wa)
    if len(tel) < 10:
        return None
    for u in db.scalars(select(Usuario).where(Usuario.celular == tel, Usuario.ativo.is_(True))):
        e = u.empresa
        if (e and e.ativo and e.ponto_whatsapp and paises.e_brasil(e) and u.na_escala
                and gps_liberado(e)):
            return u
    return None


def _chave(wa: str) -> str:
    return f"wa_ponto:{re.sub(r'[^0-9]', '', wa)}"


def _pedido_valido(db: Session, wa: str, agora: datetime) -> bool:
    c = db.get(Config, _chave(wa))
    if not c:
        return False
    try:
        return agora - datetime.fromisoformat(c.valor) <= timedelta(minutes=PEDIDO_MIN)
    except ValueError:
        return False


def _responder(wa: str, corpo: dict) -> None:
    from .whatsapp import envia, enviar_api
    if envia():
        enviar_api(wa, corpo)


def _texto(wa: str, texto: str) -> None:
    _responder(wa, {"type": "text", "text": {"body": texto[:4000], "preview_url": False}})


def _so_pelo_app(u: Usuario) -> str:
    from . import facial
    from .core import exige_foto
    if exige_foto(u.empresa):
        return "foto"
    if facial.usa(u):
        return "rosto"
    return ""


def tratar(db: Session, m: dict) -> bool:
    """Mensagem recebida. Devolve True se era assunto de ponto (aí ela não vai para o CRM nem para o robô)."""
    loc = m.get("local")
    if not loc and not pede_ponto(m.get("texto", "")):
        return False
    u = funcionario(db, m["wa"])
    if not u:
        return False
    e = u.empresa
    agora = banco.agora()
    primeiro = u.nome.split()[0] if u.nome else ""
    motivo = _so_pelo_app(u)
    if motivo:
        _texto(m["wa"], f"Oi, {primeiro}! Na {e.nome} o ponto pede {'uma foto' if motivo == 'foto' else 'o seu rosto'} "
                        "na hora, então ele é batido pelo app do Data Worke, não pelo WhatsApp.")
        return True
    if not loc:
        proximo = regras.decidir_marcacao(db, u, regras.agora_local(e))[0]
        o_que = "a sua saída" if proximo == "saida" else "a sua entrada"
        db.merge(Config(chave=_chave(m["wa"]), valor=agora.isoformat()))
        db.commit()
        _responder(m["wa"], {"type": "interactive", "interactive": {
            "type": "location_request_message",
            "body": {"text": f"Oi, {primeiro}! Para registrar {o_que} na {e.nome}, toque em \"Enviar localização\" "
                             "e mande a sua localização atual (vale pelos próximos 10 minutos)."},
            "action": {"name": "send_location"}}})
        return True

    # chegou a localização
    if not _pedido_valido(db, m["wa"], agora):
        _texto(m["wa"], "Para bater o ponto, mande a palavra \"ponto\" e depois toque em \"Enviar localização\".")
        return True
    if loc.get("nome") or loc.get("endereco"):
        _texto(m["wa"], "Essa é a localização de um lugar escolhido no mapa. Para o ponto vale só a sua "
                        "localização atual: toque em \"Enviar localização\" de novo.")
        return True
    try:
        ts = int(m.get("ts") or 0)
    except ValueError:
        ts = 0
    if not ts or abs(time.time() - ts) > LOCAL_MAX_S:
        _texto(m["wa"], "Essa localização é antiga. Mande \"ponto\" de novo e envie a localização atual.")
        return True
    db.delete(db.get(Config, _chave(m["wa"])))
    try:
        b, alertas = regras.bater(db, u, float(loc["lat"]), float(loc["lng"]), None, whatsapp=True)
    except regras.ErroPonto as ex:
        db.commit()
        _avisar(ex.alertas)
        _texto(m["wa"], f"O ponto não foi registrado: {ex}")
        return True
    except (TypeError, ValueError, KeyError):
        db.commit()
        _texto(m["wa"], "Não consegui ler a sua localização. Mande \"ponto\" de novo.")
        return True
    db.commit()
    _avisar(alertas)
    from . import rep
    nsr = db.scalar(select(rep.RegistroRep.nsr).where(rep.RegistroRep.batida_id == b.id))
    hora = regras.para_local(e, b.momento).strftime("%H:%M")
    msg = f"✅ {'Entrada' if b.tipo == 'entrada' else 'Saída'} registrada às {hora} na {e.nome}."
    if b.tipo == "entrada" and b.atraso_min > e.tolerancia_min:
        msg += f" Atraso de {b.atraso_min} min."
    if b.dentro is False:
        msg += " Você estava fora da área do local: o gestor vai conferir."
    if nsr:
        msg += f" Comprovante nº {nsr} (no app, em Meus comprovantes)."
    _texto(m["wa"], msg)
    return True


def _avisar(alertas) -> None:
    if not alertas:
        return
    try:
        from . import push
        push.avisar_alertas([a.id for a in alertas])
    except Exception as ex:
        log.warning("Ponto pelo WhatsApp: aviso ao gestor falhou: %s", ex)


def numero_exibido() -> str:
    """WhatsApp que recebe o ponto (a linha da Cloud API), para a tela de configuração: (98) 98515-1050."""
    from .whatsapp import numero_da_linha
    d = numero_da_linha()
    d = d[2:] if d.startswith("55") and len(d) in (12, 13) else d
    if len(d) == 11:
        return f"da plataforma, ({d[:2]}) {d[2:7]}-{d[7:]},"
    if len(d) == 10:
        return f"da plataforma, ({d[:2]}) {d[2:6]}-{d[6:]},"
    return "da plataforma"


def link(u) -> str:
    """Link que abre a conversa com o WhatsApp da plataforma já com "ponto" escrito (botão no app).
    Só quando a empresa usa o ponto pelo WhatsApp e a pessoa pode bater por ele."""
    from .core import gps_liberado
    e = getattr(u, "empresa", None)
    if not (e and e.ponto_whatsapp and paises.e_brasil(e) and u.celular and gps_liberado(e)) or _so_pelo_app(u):
        return ""
    from .whatsapp import numero_da_linha
    d = numero_da_linha()
    return f"https://wa.me/{d}?text=ponto" if len(d) >= 12 else ""
