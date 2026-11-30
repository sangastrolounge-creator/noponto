"""Importar as marcações de um relógio de ponto físico (REP-C ou REP-A) pelo arquivo AFD.

A empresa que já tem relógio não precisa jogar fora: tira o AFD do relógio (pen drive ou programa do
fabricante) e envia em Ponto -> Relógio de ponto. Lemos os dois formatos:
- Portaria 671/2021: registro tipo 3 = NSR(9) "3" data e hora "AAAA-MM-DDThh:mm:00-0300"(24) CPF(12) CRC(4);
  registro tipo 7 (REP-P) com o mesmo começo.
- Portaria 1510/2009 (relógios antigos): tipo 3 = NSR(9) "3" data DDMMAAAA(8) hora HHMM(4) PIS(12).
Cada marcação acha o funcionário pelo CPF ou pelo PIS da ficha (Equipe -> ficha -> Documentos).

Regras:
- O relógio não diz se é entrada ou saída: segue a sequência (depois de uma entrada aberta há menos de
  18 horas vem a saída). O dia e o turno seguem a mesma regra do lançamento do gestor.
- Não entra: marcação repetida (mesma pessoa, mesmo minuto), fora das datas escolhidas, em período já
  fechado, ou de quem não tem CPF/PIS cadastrado (a prévia mostra quem é, para cadastrar e enviar de novo).
- A marcação entra como do relógio (origem "relogio", com o NSR do AFD na observação). Não gera alerta
  nem comprovante do Data Worke: o registro legal dela é o AFD do próprio relógio.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import apuracao, regras
from .core import avisar, exigir_csrf, gestor_logado, ir, render
from .db import Batida, DadosRH, Usuario, get_db

rota = APIRouter()
CSRF = [Depends(exigir_csrf)]
MAX_BYTES = 8 * 1024 * 1024
JANELA_SAIDA = timedelta(hours=18)


@dataclass
class Marca:
    nsr: str
    ident: str        # CPF ou PIS (só números, 11)
    tipo_id: str      # "cpf" ou "pis"
    local: datetime | None = None    # hora local (1510)
    utc: datetime | None = None      # hora em UTC (671, que traz o fuso)


@dataclass
class Leitura:
    marcas: list[Marca] = field(default_factory=list)
    cnpj: str = ""
    formato: str = ""
    linhas_ruins: int = 0


def ler(conteudo: bytes) -> Leitura:
    texto = conteudo.decode("latin-1", errors="replace")
    r = Leitura()
    for bruta in texto.splitlines():
        ln = bruta.rstrip("\r\n")
        if len(ln) < 10 or not ln[:9].isdigit():
            continue
        tipo = ln[9]
        if tipo == "1" and not r.cnpj:
            r.cnpj = re.sub(r"\D", "", ln[11:25])
        elif tipo in ("3", "7"):
            try:
                if len(ln) >= 46 and ln[14] == "-" and ln[20] == "T":       # Portaria 671
                    dt = datetime.strptime(ln[10:34], "%Y-%m-%dT%H:%M:%S%z")
                    utc = dt.astimezone(timezone.utc).replace(tzinfo=None)
                    r.marcas.append(Marca(ln[:9], re.sub(r"\D", "", ln[34:46])[-11:], "cpf", utc=utc))
                    r.formato = r.formato or "Portaria 671"
                elif tipo == "3" and len(ln) >= 34:                           # Portaria 1510
                    local = datetime.strptime(ln[10:22], "%d%m%Y%H%M")
                    r.marcas.append(Marca(ln[:9], re.sub(r"\D", "", ln[22:34])[-11:], "pis", local=local))
                    r.formato = r.formato or "Portaria 1510"
                else:
                    r.linhas_ruins += 1
            except ValueError:
                r.linhas_ruins += 1
    return r


def _pessoas(db: Session, empresa_id: int) -> dict[tuple[str, str], Usuario]:
    mapa = {}
    for rh, u in db.execute(select(DadosRH, Usuario).join(Usuario, Usuario.id == DadosRH.usuario_id)
                            .where(DadosRH.empresa_id == empresa_id, Usuario.ativo.is_(True))):
        for tipo, valor in (("cpf", rh.cpf), ("pis", rh.pis)):
            d = re.sub(r"\D", "", valor or "")
            if len(d) == 11:
                mapa[(tipo, d)] = u
    return mapa


def analisar(db: Session, e, leitura: Leitura, de: date, ate: date) -> dict:
    """O que entraria, sem gravar nada."""
    pessoas = _pessoas(db, e.id)
    entram, sem_cadastro, fora, fechado, repetidas = [], {}, 0, 0, 0
    vistos = set()
    for m in leitura.marcas:
        utc = m.utc or regras.para_utc(e, m.local)
        local = regras.para_local(e, utc)
        if not (de <= local.date() <= ate):
            fora += 1
            continue
        u = pessoas.get((m.tipo_id, m.ident))
        if not u:
            sem_cadastro[(m.tipo_id, m.ident)] = sem_cadastro.get((m.tipo_id, m.ident), 0) + 1
            continue
        if apuracao.esta_fechado(db, e, local.date()):
            fechado += 1
            continue
        minuto = utc.replace(second=0, microsecond=0)
        chave = (u.id, minuto)
        if chave in vistos or db.scalar(select(Batida.id).where(
                Batida.usuario_id == u.id, regras.VALIDA,
                Batida.momento >= minuto, Batida.momento < minuto + timedelta(minutes=1)).limit(1)):
            repetidas += 1
            continue
        vistos.add(chave)
        entram.append((u, minuto, local.replace(second=0, microsecond=0), m.nsr))
    por_pessoa: dict[int, dict] = {}
    for u, _, local, _ in entram:
        p = por_pessoa.setdefault(u.id, {"nome": u.nome, "n": 0, "de": local, "ate": local})
        p["n"] += 1
        p["de"], p["ate"] = min(p["de"], local), max(p["ate"], local)
    return {"entram": entram, "por_pessoa": sorted(por_pessoa.values(), key=lambda p: p["nome"].lower()),
            "sem_cadastro": sorted(sem_cadastro.items()), "fora": fora, "fechado": fechado, "repetidas": repetidas}


def importar(db: Session, e, entram: list) -> int:
    """Grava as marcações (em ordem de hora, por pessoa), decidindo entrada ou saída pela sequência."""
    n = 0
    for u, utc, local, nsr in sorted(entram, key=lambda x: (x[0].id, x[1])):
        ant = db.scalar(select(Batida).where(Batida.usuario_id == u.id, regras.VALIDA, Batida.momento < utc)
                        .order_by(Batida.momento.desc()).limit(1))
        b = Batida(empresa_id=e.id, usuario_id=u.id, momento=utc, origem="relogio", dentro=True,
                   obs=f"relógio de ponto (AFD), NSR {int(nsr)}"[:200])
        if ant and ant.tipo == "entrada" and utc - ant.momento <= JANELA_SAIDA:
            b.tipo, b.dia, b.turno_id = "saida", ant.dia, ant.turno_id
        else:
            b.tipo = "entrada"
            t = regras.turno_para_entrada(db, u, local)
            b.dia, b.turno_id = (t.data, t.id) if t else (regras.dia_de(local), None)
            if t and not db.scalar(select(Batida.id).where(Batida.turno_id == t.id, regras.VALIDA).limit(1)):
                b.atraso_min = max(0, int((local - regras.intervalo(t)[0]).total_seconds() // 60))
        db.add(b)
        db.flush()
        n += 1
    return n


# ------------------------------------------------------------------ telas
def _datas(e, de: str, ate: str) -> tuple[date, date]:
    hoje = regras.hoje(e)
    try:
        d1 = date.fromisoformat(de) if de else (hoje.replace(day=1) - timedelta(days=1)).replace(day=1)
        d2 = date.fromisoformat(ate) if ate else hoje
    except ValueError:
        d1, d2 = (hoje.replace(day=1) - timedelta(days=1)).replace(day=1), hoje
    return min(d1, d2), max(d1, d2)


@rota.get("/painel/ponto/relogio")
def tela(request: Request, u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    from . import relogio_coletor as rc
    de, ate = _datas(u.empresa, "", "")
    return render(request, "painel_relogio.html", u=u, e=u.empresa, aba="ponto", de=de, ate=ate, previa=None,
                  coletores=rc.coletores_da(db, u.empresa_id), coletor_novo=rc.novo_da_sessao(request),
                  situacao_coletor=rc.situacao, max_coletores=rc.MAX_COLETORES)


async def _ler_envio(request: Request, arquivo: UploadFile | None, conteudo: str) -> tuple[bytes, str]:
    if arquivo is not None and arquivo.filename:
        dados = await arquivo.read(MAX_BYTES + 1)
        if len(dados) > MAX_BYTES:
            return b"", "Arquivo grande demais (máximo 8 MB). Gere o AFD só do período que quer importar."
        return dados, ""
    if conteudo:
        return conteudo.encode("latin-1", errors="replace"), ""
    return b"", "Escolha o arquivo AFD do relógio."


@rota.post("/painel/ponto/relogio", dependencies=CSRF)
async def previa(request: Request, arquivo: UploadFile | None = File(None), conteudo: str = Form(""),
                 de: str = Form(""), ate: str = Form(""), confirmar: str = Form(""),
                 u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    d1, d2 = _datas(e, de, ate)
    dados, erro = await _ler_envio(request, arquivo, conteudo)
    leitura = ler(dados) if dados else Leitura()
    if not erro and not leitura.marcas:
        erro = ("Não achei marcações neste arquivo. Envie o AFD (Arquivo Fonte de Dados) tirado do relógio, "
                "no formato da Portaria 671 ou da 1510.")
    if erro:
        return render(request, "painel_relogio.html", 400, u=u, e=e, aba="ponto", de=d1, ate=d2, previa=None,
                      erro=erro)
    plano = analisar(db, e, leitura, d1, d2)
    if confirmar and plano["entram"]:
        n = importar(db, e, plano["entram"])
        regras.registrar(db, e.id, u.nome, "relógio de ponto",
                         f"{n} marcação(ões) importada(s) do AFD do relógio, de {d1:%d/%m/%Y} a {d2:%d/%m/%Y}.")
        db.commit()
        avisar(request, f"{n} marcação(ões) do relógio importada(s). Confira em Ponto → Batidas e horas.")
        return ir("/painel/ponto/relogio")
    cnpj_outro = bool(leitura.cnpj and e.cpf_cnpj and leitura.cnpj.lstrip("0") != re.sub(r"\D", "", e.cpf_cnpj).lstrip("0"))
    return render(request, "painel_relogio.html", u=u, e=e, aba="ponto", de=d1, ate=d2, previa=plano,
                  leitura=leitura, conteudo=dados.decode("latin-1"), cnpj_outro=cnpj_outro)
