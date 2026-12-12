"""Excluir uma empresa pelo Master, de vez: a empresa, a equipe, o ponto, as escalas, os arquivos (fotos,
anexos, fotos de perfil, logo) e tudo o que depende disso.

Travas:
- não exclui a empresa de quem está no Master, nem uma empresa com alguém com acesso ao Master;
- não exclui com cobrança automática ativa no Asaas (encerre antes);
- é preciso digitar o nome da empresa para confirmar.

A exclusão segue as chaves estrangeiras do banco: apaga as linhas que dependem da empresa (direta ou
indiretamente) e, nas referências opcionais de outras tabelas (por exemplo, um lead do CRM), só limpa o
vínculo. Assim nenhuma tabela nova fica para trás sem precisar mexer aqui.

Registros da plataforma (pagamentos e comissões) são contábeis, e o registro do REP-P (ARP, de onde sai o
AFD) é obrigação legal por 5 anos (Portaria 671): se a empresa tem algum, eles ficam, junto com o cadastro
da empresa (bloqueada), e todo o resto é apagado. Atende o pedido de exclusão do cliente (LGPD, art. 16:
guarda para cumprir obrigação legal). O ARP só sai junto se o Master marcar (empresa de teste)."""
import shutil

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import Session

from . import db as banco
from .core import admin_logado, avisar, exigir_csrf, ir, log
from .db import Base, Empresa, Usuario, get_db

rota = APIRouter()
LOTE = 500


def _lotes(ids):
    ids = sorted(ids)
    for i in range(0, len(ids), LOTE):
        yield ids[i:i + LOTE]


def motivo_para_nao_excluir(db: Session, alvo: Empresa, quem: Usuario) -> str | None:
    if alvo.id == quem.empresa_id:
        return "Você não pode excluir a sua própria empresa."
    if any(p.acesso_master for p in db.scalars(select(Usuario).where(Usuario.empresa_id == alvo.id))):
        return "Esta empresa tem alguém com acesso ao Master. Tire o acesso antes de excluir."
    if alvo.asaas_assinatura_id:
        return "Encerre a cobrança automática no Asaas antes de excluir a empresa."
    return None


MANTER = ("pagamentos", "comissoes", "rep_registros")   # registros contábeis e legais da plataforma


def _manter(apagar_arp: bool) -> tuple[str, ...]:
    return tuple(n for n in MANTER if not (apagar_arp and n == "rep_registros"))


def guarda_registros(db: Session, eid: int, apagar_arp: bool = False) -> bool:
    """A empresa tem pagamento, comissão ou registro do REP-P: o cadastro e esses registros ficam."""
    for nome in _manter(apagar_arp):
        t = Base.metadata.tables.get(nome)
        if t is not None and "empresa_id" in t.c and db.scalar(select(exists().where(t.c.empresa_id == eid))):
            return True
    return False


def apagar_empresa(db: Session, eid: int, apagar_arp: bool = False) -> dict[str, int]:
    """Apaga tudo o que depende da empresa. Se ela tem registros contábeis (MANTER), eles e o cadastro da
    empresa ficam; senão, a empresa também sai. Devolve quantas linhas saíram de cada tabela."""
    tabelas = Base.metadata.sorted_tables
    manter = guarda_registros(db, eid, apagar_arp)
    pular = set(_manter(apagar_arp)) if manter else set()
    apagar: dict[str, set[int]] = {"empresas": {eid}}
    # 1) o que depende da empresa por vínculo obrigatório (repete até não achar mais nada)
    achou = True
    while achou:
        achou = False
        for t in tabelas:
            if "id" not in t.c or t.name in pular:
                continue
            for fk in t.foreign_keys:
                ids = apagar.get(fk.column.table.name)
                if not ids or fk.parent.nullable:
                    continue
                for lote in _lotes(ids):
                    novos = set(db.scalars(select(t.c.id).where(fk.parent.in_(lote)))) - apagar.get(t.name, set())
                    if novos:
                        apagar.setdefault(t.name, set()).update(novos)
                        achou = True
    arquivos = dict(logo=db.scalar(select(Empresa.logo).where(Empresa.id == eid)) or "")
    if manter:
        apagar.pop("empresas")          # o cadastro fica, por causa dos registros contábeis
    # 2) vínculos opcionais que apontam para o que sai: só limpa o vínculo
    for t in tabelas:
        if t.name in pular:
            continue
        for fk in t.foreign_keys:
            ids = apagar.get(fk.column.table.name)
            if ids and fk.parent.nullable:
                for lote in _lotes(ids):
                    db.execute(update(t).where(fk.parent.in_(lote)).values({fk.parent.name: None}))
    # 3) apaga das filhas para as mães (tabelas sem id próprio saem pelos vínculos)
    contagem: dict[str, int] = {}
    for t in reversed(tabelas):
        if t.name in pular:
            continue
        if "id" in t.c:
            for lote in _lotes(apagar.get(t.name, ())):
                contagem[t.name] = contagem.get(t.name, 0) + db.execute(delete(t).where(t.c.id.in_(lote))).rowcount
        else:
            for fk in t.foreign_keys:
                for lote in _lotes(apagar.get(fk.column.table.name, ())):
                    n = db.execute(delete(t).where(fk.parent.in_(lote))).rowcount
                    contagem[t.name] = contagem.get(t.name, 0) + n
    # 3b) colunas empresa_id sem chave estrangeira (o id pode ser reaproveitado por uma empresa nova):
    #     o plano personalizado da empresa sai; nas outras (ex.: lead do CRM), só limpa o vínculo
    if "empresas" in apagar:
        for t in tabelas:
            col = t.c.get("empresa_id")
            if col is None or col.foreign_keys or t.name == "empresas":
                continue
            if t.name == "planos":
                contagem["planos"] = db.execute(delete(t).where(col == eid)).rowcount
            elif col.nullable:
                db.execute(update(t).where(col == eid).values(empresa_id=None))
    db.flush()
    # 4) arquivos
    for pasta in (banco.PASTA_FOTOS / str(eid), banco.PASTA_ANEXOS / str(eid)):
        shutil.rmtree(pasta, ignore_errors=True)
    perfis = banco.PASTA_DADOS / "perfis"
    if perfis.exists():
        for f in perfis.glob(f"{eid}-*"):
            f.unlink(missing_ok=True)
    if arquivos["logo"]:
        from .logo_empresa import _apagar as apagar_logo
        apagar_logo(arquivos["logo"])
    if manter:
        e = db.get(Empresa, eid)
        e.ativo, e.logo = False, ""
        marca = f"Dados apagados em {banco.agora():%d/%m/%Y}; ficaram o cadastro e os registros contábeis."
        e.obs_master = ((e.obs_master or "") + "\n" + marca).strip()
        db.flush()
    return {k: v for k, v in contagem.items() if v}


@rota.post("/master/empresas/{empresa_id}/excluir", dependencies=[Depends(exigir_csrf)])
def excluir(empresa_id: int, request: Request, confirma: str = Form(""), apagar_arp: str = Form(""),
            u: Usuario = Depends(admin_logado), db: Session = Depends(get_db)):
    alvo = db.get(Empresa, empresa_id)
    if not alvo:
        avisar(request, "Empresa não encontrada.", "erro")
        return ir("/master")
    erro = motivo_para_nao_excluir(db, alvo, u)
    if not erro and " ".join(confirma.split()).casefold() != " ".join(alvo.nome.split()).casefold():
        erro = "Para excluir, digite o nome da empresa exatamente como aparece."
    if erro:
        avisar(request, erro, "erro")
        return ir(f"/master/empresas/{empresa_id}#excluir")
    nome = alvo.nome
    contagem = apagar_empresa(db, empresa_id, apagar_arp=bool(apagar_arp))
    ficou = db.get(Empresa, empresa_id) is not None
    db.commit()
    log.warning("empresa excluida pelo master: id=%s nome=%s por=%s linhas=%s cadastro_mantido=%s",
                empresa_id, nome, u.email, sum(contagem.values()), ficou)
    if ficou:
        avisar(request, f"Dados de {nome} apagados: equipe, ponto e arquivos. Ficaram só o cadastro (bloqueado) "
                        "e os registros que a lei manda guardar (pagamentos e o registro do ponto para o AFD).")
        return ir(f"/master/empresas/{empresa_id}")
    avisar(request, f"Empresa {nome} excluída, com a equipe, o ponto e os arquivos dela.")
    return ir("/master")
