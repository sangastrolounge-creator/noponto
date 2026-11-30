"""Conferência da folha de ponto pelo colaborador, no fechamento.

A lei não obriga o colaborador a assinar a folha (CLT, art. 74; Portaria MTP 671/2021), então tudo
aqui é opcional: a empresa liga ou desliga o pedido no Fechamento, e o colaborador escolhe entre
assinar (com a senha) ou pedir revisão de um dia, sem nada travado para quem não responder.

Ao assinar, guardamos um código de integridade (SHA-256) do que ele conferiu: o período, os totais
do fechamento e as batidas. Se algo mudar depois (o período reaberto e fechado de novo, por
exemplo), o código deixa de conferir e a tela do gestor mostra isso."""
import hashlib
import json

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from sqlalchemy import Integer, select
from sqlalchemy.orm import Session

from . import push, regras
from . import db as banco
from .core import avisar, da_empresa, exigir_csrf, gestor_logado, ir
from .db import Batida, FechamentoLinha, Usuario, get_db

rota = APIRouter()
CSRF = [Depends(exigir_csrf)]

# Totais do fechamento que entram no código (todas as colunas de número, menos as chaves).
_TOTAIS = sorted(c.name for c in FechamentoLinha.__table__.columns
                 if isinstance(c.type, Integer) and c.name not in ("id", "fechamento_id", "empresa_id", "usuario_id"))


def conteudo(db: Session, linha: FechamentoLinha) -> str:
    """O que o colaborador conferiu, num texto estável (sempre igual para os mesmos dados)."""
    f = linha.fechamento
    batidas = db.scalars(select(Batida).where(
        Batida.usuario_id == linha.usuario_id, Batida.anulada.is_(False),
        Batida.dia.between(f.inicio, f.fim)).order_by(Batida.momento, Batida.id))
    return json.dumps({
        "empresa": linha.empresa_id, "colaborador": linha.usuario_id,
        "inicio": f.inicio.isoformat(), "fim": f.fim.isoformat(),
        "totais": {k: getattr(linha, k) or 0 for k in _TOTAIS},
        "batidas": [[b.dia.isoformat(), b.momento.strftime("%Y-%m-%dT%H:%M:%S"), b.tipo] for b in batidas],
    }, sort_keys=True, separators=(",", ":"))


def codigo(db: Session, linha: FechamentoLinha) -> str:
    return hashlib.sha256(conteudo(db, linha).encode()).hexdigest()


def mostrar(cod: str) -> str:
    """Os primeiros 16 caracteres do código, em grupos de 4, para ler na folha."""
    c = (cod or "")[:16].upper()
    return "-".join(c[i:i + 4] for i in range(0, len(c), 4))


def confere(db: Session, linha: FechamentoLinha | None) -> bool | None:
    """True se a folha ainda é a que foi assinada; None se não há assinatura com código."""
    if not linha or not linha.aceite_em or not linha.aceite_codigo:
        return None
    return codigo(db, linha) == linha.aceite_codigo


def aparelho(request: Request) -> str:
    return (request.headers.get("user-agent") or "")[:200]


@rota.post("/painel/fechamento/conferencia", dependencies=CSRF)
def conferencia(request: Request, ligar: str = Form(""), u: Usuario = Depends(gestor_logado),
                db: Session = Depends(get_db)):
    e = u.empresa
    e.folha_conferencia = bool(ligar)
    regras.registrar(db, e.id, u.nome, "conferência da folha",
                     "Ligou o pedido para cada colaborador conferir e assinar a folha no app."
                     if e.folha_conferencia else
                     "Desligou o pedido para cada colaborador conferir e assinar a folha no app.")
    db.commit()
    avisar(request, "No próximo fechamento, cada colaborador recebe a folha no app para conferir."
           if e.folha_conferencia else "O fechamento não vai mais pedir que os colaboradores confiram a folha.")
    return ir("/painel/fechamento#fechados")


@rota.post("/painel/fechamento/linha/{lid}/responder", dependencies=CSRF)
def responder(request: Request, tarefas_bg: BackgroundTasks, lid: int, texto: str = Form(""),
              u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    linha = da_empresa(db, FechamentoLinha, lid, u)
    texto = texto.strip()[:500]
    if not linha.contestacao:
        avisar(request, "Essa folha não tem pedido de revisão.", "erro")
    elif len(texto) < 3:
        avisar(request, "Escreva a resposta para o colaborador.", "erro")
    else:
        f = linha.fechamento
        linha.resposta, linha.resposta_por, linha.resposta_em = texto, u.nome, banco.agora()
        regras.registrar(db, u.empresa_id, u.nome, "revisão da folha respondida",
                         f"Respondeu {linha.usuario.nome} sobre a folha de {f.inicio:%d/%m/%Y} a "
                         f"{f.fim:%d/%m/%Y}: {texto[:150]}")
        db.commit()
        tarefas_bg.add_task(push.avisar_usuarios, [
            (linha.usuario_id, "Resposta sobre a sua folha", texto[:120], f"/app/folha/{linha.id}")])
        avisar(request, f"Resposta enviada para {linha.usuario.primeiro_nome}.")
    return ir("/painel/fechamento#fechados")
