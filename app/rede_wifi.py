"""Ponto pela internet do local (o IP do roteador).

O gestor, conectado ao Wi-Fi da loja, cadastra a rede: o Data Worke guarda o IP público daquela internet (IPv4
exato; no IPv6, o prefixo /64 do roteador, que é o mesmo para todos os aparelhos da rede). Com a conferência
ligada (Empresa.rede_modo), o ponto pelo celular vale quando chega por uma rede aprovada do local onde a pessoa
pode bater (as mesmas regras de lotação e escala da cerca, regras.lugares):
  "wifi"     -> só pelo Wi-Fi do local; de outra rede o ponto é recusado
  "wifi_gps" -> pelo Wi-Fi do local ou, fora dele, pela cerca virtual (GPS), como antes
O IP da operadora pode mudar. Quando alguém bate dentro da área pelo GPS e o IP não está cadastrado, ele fica
como rede sugerida e o gestor aprova com um clique em Locais. O navegador não informa o nome da rede (SSID): por
isso a conferência é pelo IP. Ponto guardado sem internet e enviado depois não passa por aqui (vale o GPS)."""
import ipaddress

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import db as banco
from . import regras
from .core import avisar, exigir_csrf, gestor_logado, ip, ir
from .db import Empresa, Local, RedeWifi, Turno, Usuario, get_db

rota = APIRouter()
CSRF = [Depends(exigir_csrf)]
MODOS = ("", "wifi", "wifi_gps")
LIMITE = 30   # redes por empresa (aprovadas e sugeridas)


def normalizar(endereco: str) -> str | None:
    """IP do cliente -> chave da rede: IPv4 como está; IPv6 pelo prefixo /64. Inválido -> None."""
    try:
        a = ipaddress.ip_address((endereco or "").strip().split("%")[0])
    except ValueError:
        return None
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    if a.version == 4:
        return str(a)
    return str(ipaddress.ip_network(f"{a}/64", strict=False))


def mostrar(rede: str) -> str:
    return rede[:-3] + " (IPv6)" if rede.endswith("/64") else rede


def locais_permitidos(db: Session, e: Empresa, t: Turno | None, u: Usuario | None) -> list[int | None]:
    """Locais onde a pessoa pode bater agora (None = principal), com as regras de regras.lugares."""
    extras = [l.id for l in db.scalars(select(Local).where(Local.empresa_id == e.id, Local.ativo.is_(True)))]
    if t and t.so_principal and not t.local_id:
        return [None]
    if t and t.local_id and t.local_id in extras:
        return [t.local_id]
    if u is not None and e.ponto_na_lotacao:
        if u.local_id and u.local_id in extras:
            return [u.local_id]
        if not u.local_id:
            return [None]
    return [None] + extras


def _nome_local(db: Session, local_id: int | None) -> str:
    return (db.get(Local, local_id).nome if local_id else "") or ""


def conferir(db: Session, e: Empresa, t: Turno | None, u: Usuario, endereco: str) -> RedeWifi | None:
    """Rede aprovada, de um local permitido, por onde o ponto chegou (ou None)."""
    chave = normalizar(endereco)
    if not chave:
        return None
    permitidos = locais_permitidos(db, e, t, u)
    for r in db.scalars(select(RedeWifi).where(RedeWifi.empresa_id == e.id, RedeWifi.aprovada.is_(True),
                                               RedeWifi.rede == chave)):
        if r.local_id in permitidos:
            r.visto_em = banco.agora()
            return r
    return None


def tem_rede(db: Session, e: Empresa) -> bool:
    return bool(db.scalar(select(RedeWifi.id).where(RedeWifi.empresa_id == e.id,
                                                    RedeWifi.aprovada.is_(True)).limit(1)))


def _ja_tem(db: Session, empresa_id: int, chave: str, local_id: int | None) -> RedeWifi | None:
    por_local = RedeWifi.local_id.is_(None) if local_id is None else RedeWifi.local_id == local_id
    return db.scalar(select(RedeWifi).where(RedeWifi.empresa_id == empresa_id, RedeWifi.rede == chave,
                                            por_local).limit(1))


def sugerir(db: Session, e: Empresa, nome_local: str, endereco: str, u: Usuario) -> bool:
    """Ponto dentro da área (GPS) por uma internet não cadastrada: anota quem bateu por ela. Quando a segunda
    pessoa diferente bate pela mesma internet, ela aparece para o gestor aprovar (True = avisar agora). Assim o
    4G de um funcionário não vira sugestão; o IP novo da loja, por onde todos passam, vira."""
    chave = normalizar(endereco)
    if not chave:
        return False
    local_id = None
    if nome_local:
        local_id = db.scalar(select(Local.id).where(Local.empresa_id == e.id, Local.nome == nome_local).limit(1))
    r = _ja_tem(db, e.id, chave, local_id)
    if r is None:
        total = db.scalar(select(func.count(RedeWifi.id)).where(RedeWifi.empresa_id == e.id)) or 0
        if total < LIMITE:
            db.add(RedeWifi(empresa_id=e.id, local_id=local_id, nome="", rede=chave, aprovada=False,
                            pessoas=str(u.id), criado_por=u.nome[:120], visto_em=banco.agora()))
        return False
    if r.aprovada or r.descartada:
        return False
    ids = [x for x in r.pessoas.split(",") if x]
    r.visto_em = banco.agora()
    if str(u.id) in ids or len(ids) >= 20:
        return False
    ids.append(str(u.id))
    r.pessoas = ",".join(ids)
    return len(ids) == 2


def da_tela(db: Session, e: Empresa) -> dict:
    """Redes para a tela de Locais."""
    redes = list(db.scalars(select(RedeWifi).where(RedeWifi.empresa_id == e.id).order_by(RedeWifi.id)))
    nomes = {l.id: l.nome for l in db.scalars(select(Local).where(Local.empresa_id == e.id))}
    linhas = [{"id": r.id, "local": nomes.get(r.local_id, "") if r.local_id else "", "nome": r.nome,
               "rede": mostrar(r.rede), "aprovada": r.aprovada, "criado_por": r.criado_por,
               "pessoas": len([x for x in r.pessoas.split(",") if x]), "descartada": r.descartada,
               "visto_em": regras.para_local(e, r.visto_em) if r.visto_em else None} for r in redes]
    return {"aprovadas": [x for x in linhas if x["aprovada"]],
            "sugeridas": [x for x in linhas if not x["aprovada"] and not x["descartada"] and x["pessoas"] >= 2]}


@rota.post("/painel/rede-wifi/nova", dependencies=CSRF)
def rede_nova(request: Request, local_id: str = Form(""), nome: str = Form(""),
              u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    """Cadastra a internet por onde o gestor está acessando agora (ele precisa estar no Wi-Fi do local)."""
    e = u.empresa
    chave = normalizar(ip(request))
    lid = int(local_id) if local_id.isdigit() else None
    if lid and not db.scalar(select(Local.id).where(Local.id == lid, Local.empresa_id == e.id)):
        lid = None
    r = _ja_tem(db, e.id, chave, lid) if chave else None
    total = db.scalar(select(func.count(RedeWifi.id)).where(RedeWifi.empresa_id == e.id)) or 0
    if not chave:
        avisar(request, "Não consegui ler o endereço da sua internet. Tente de novo.", "erro")
    elif total >= LIMITE and not r:
        avisar(request, "Limite de redes atingido. Remova uma rede antiga antes.", "erro")
    else:
        nome = nome.strip()[:60] or "Wi-Fi"
        if r and r.aprovada:
            avisar(request, "Esta internet já está cadastrada para este local.")
            return ir("/painel/locais#wifi")
        if r:
            r.aprovada, r.descartada, r.nome = True, False, nome
        else:
            db.add(RedeWifi(empresa_id=e.id, local_id=lid, nome=nome, rede=chave, aprovada=True,
                            criado_por=u.nome[:120]))
        onde = _nome_local(db, lid) or e.nome
        regras.registrar(db, e.id, u.nome, "rede do local", f"{onde}: {nome} ({mostrar(chave)}) cadastrada.")
        db.commit()
        avisar(request, "Rede cadastrada. O ponto pelo celular conectado a ela já é aceito neste local."
               if e.rede_modo else "Rede cadastrada. Ligue a conferência pela rede logo abaixo para valer no ponto.")
    return ir("/painel/locais#wifi")


@rota.post("/painel/rede-wifi/{rid}", dependencies=CSRF)
def rede_acao(request: Request, rid: int, acao: str = Form(""), u: Usuario = Depends(gestor_logado),
              db: Session = Depends(get_db)):
    """Aprovar uma rede sugerida, ou remover/descartar uma rede."""
    r = db.get(RedeWifi, rid)
    if not r or r.empresa_id != u.empresa_id:
        return ir("/painel/locais#wifi")
    onde = _nome_local(db, r.local_id) or u.empresa.nome
    if acao == "aprovar" and not r.aprovada:
        r.aprovada, r.descartada, r.nome = True, False, r.nome or "Wi-Fi"
        regras.registrar(db, u.empresa_id, u.nome, "rede do local", f"{onde}: {mostrar(r.rede)} aprovada.")
        avisar(request, "Rede aprovada.")
    elif acao == "remover" and r.aprovada:
        db.delete(r)
        regras.registrar(db, u.empresa_id, u.nome, "rede do local", f"{onde}: {mostrar(r.rede)} removida.")
        avisar(request, "Rede removida.")
    elif acao == "remover":
        r.descartada = True    # fica guardada para não voltar a ser sugerida
        regras.registrar(db, u.empresa_id, u.nome, "rede do local", f"{onde}: {mostrar(r.rede)} descartada.")
        avisar(request, "Sugestão descartada.")
    db.commit()
    return ir("/painel/locais#wifi")


@rota.post("/painel/config/rede-wifi", dependencies=CSRF)
def rede_modo(request: Request, modo: str = Form(""), u: Usuario = Depends(gestor_logado),
              db: Session = Depends(get_db)):
    """Liga ou desliga a conferência do ponto pela internet do local (só o dono: /painel/config)."""
    e = u.empresa
    modo = modo if modo in MODOS else ""
    if modo and not tem_rede(db, e):
        avisar(request, "Cadastre ao menos uma rede antes de ligar a conferência.", "erro")
        return ir("/painel/locais#wifi")
    e.rede_modo = modo
    textos = {"": "Conferência pela rede desligada.", "wifi": "Ponto pelo celular só pelo Wi-Fi do local.",
              "wifi_gps": "Ponto pelo celular pelo Wi-Fi do local ou pela cerca virtual (GPS)."}
    regras.registrar(db, e.id, u.nome, "rede do local", textos[modo])
    db.commit()
    avisar(request, textos[modo])
    return ir("/painel/locais#wifi")
