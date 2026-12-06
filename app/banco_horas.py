"""Relatório do banco de horas (Brasil): saldo de cada funcionário, a evolução período a período (os
fechamentos e o período em aberto), os ajustes e as horas perto de vencer.

Vencimento (CLT, art. 59): a hora guardada no banco tem que ser compensada no prazo do acordo (Config
banco_meses: 6 meses no acordo individual, 12 no coletivo, 1 no mês). Conta em ordem de chegada: o débito de um
período (atrasos, saídas antes, ajustes negativos como horas pagas na folha) consome primeiro as horas mais
antigas. Cada período entra com a data do seu início (o lado mais cauteloso: avisa antes)."""
import io
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import paises, regras, setores
from .core import gestor_logado, ir, render
from .db import Fechamento, FechamentoLinha, Usuario, get_db

rota = APIRouter()
PERIODOS = 6          # colunas de períodos fechados na tabela
AVISO_DIAS = 30       # "vence em breve"


def mais_meses(d: date, meses: int) -> date:
    m = d.month - 1 + meses
    a, m = d.year + m // 12, m % 12 + 1
    for dia in (d.day, 30, 29, 28):
        try:
            return date(a, m, dia)
        except ValueError:
            continue
    return date(a, m, 28)


def lotes(periodos: list[dict], meses: int, hoje: date) -> dict:
    """Horas guardadas por ordem de chegada. periodos: dicts com inicio, credito, debito e saldo_anterior (o
    primeiro). Devolve o que vence em breve, o que já venceu e o próximo vencimento."""
    guardado: list[list] = []    # [data, minutos]
    devendo = 0
    if periodos:
        ant = periodos[0]["saldo_anterior"]
        if ant > 0:
            guardado.append([periodos[0]["inicio"], ant])
        elif ant < 0:
            devendo = -ant
    for p in periodos:
        c, d = p["credito"], p["debito"]
        pago = min(c, devendo)
        devendo -= pago
        c -= pago
        if c > 0:
            guardado.append([p["inicio"], c])
        while d > 0 and guardado:
            usa = min(d, guardado[0][1])
            guardado[0][1] -= usa
            d -= usa
            if not guardado[0][1]:
                guardado.pop(0)
        devendo += d
    vencido = breve = 0
    proximo = None
    for dia, m in guardado:
        vence = mais_meses(dia, meses)
        if vence <= hoje:
            vencido += m
        else:
            if vence <= hoje + timedelta(days=AVISO_DIAS):
                breve += m
            proximo = vence if proximo is None else min(proximo, vence)
    return {"vencido": vencido, "breve": breve, "proximo": proximo}


def montar(db: Session, e, setor: str = "") -> dict:
    """Linhas do relatório, uma por funcionário ativo (ou com histórico), em ordem de nome."""
    hoje = regras.hoje(e)
    fechs = list(db.scalars(select(Fechamento).where(Fechamento.empresa_id == e.id).order_by(Fechamento.fim)))
    colunas = fechs[-PERIODOS:]
    hist: dict[int, list[FechamentoLinha]] = {}
    for li in db.scalars(select(FechamentoLinha).join(Fechamento).where(FechamentoLinha.empresa_id == e.id)
                         .order_by(Fechamento.fim)):
        hist.setdefault(li.usuario_id, []).append(li)
    ini, fim = paises.regras_de(e).periodo_aberto(db, e)
    aberto = {r["u"].id: r for r in paises.regras_de(e).apurar(db, e, ini, fim)}
    sid = setores.ler_filtro(db, e.id, setor)
    pessoas = list(db.scalars(select(Usuario).where(Usuario.empresa_id == e.id, Usuario.cadastro_excluido_em.is_(None))
                              .order_by(Usuario.nome)))
    linhas = []
    for u in pessoas:
        if u.id not in aberto and u.id not in hist:
            continue
        if not setores.no_setor(u, sid):
            continue
        hs = hist.get(u.id, [])
        periodos = [{"inicio": li.fechamento.inicio, "fim": li.fechamento.fim,
                     "credito": li.extra_normal + li.extra_especial + max(li.ajustes, 0),
                     "debito": li.debito + max(-li.ajustes, 0), "ajustes": li.ajustes,
                     "extras": li.extra_normal + li.extra_especial, "atrasos": li.debito,
                     "saldo_anterior": li.saldo_anterior, "saldo": li.saldo_final, "aberto": False} for li in hs]
        r = aberto.get(u.id)
        if r:
            ex = r["extra_normal"] + r["extra_especial"]
            periodos.append({"inicio": ini, "fim": fim, "credito": ex + max(r["ajustes"], 0),
                             "debito": r["debito"] + max(-r["ajustes"], 0), "ajustes": r["ajustes"], "extras": ex,
                             "atrasos": r["debito"], "saldo_anterior": r["saldo_anterior"], "saldo": r["saldo_final"],
                             "aberto": True})
        if not periodos:
            continue
        por_fech = {li.fechamento_id: li.saldo_final for li in hs}
        venc = lotes(periodos, e.banco_meses or 6, hoje)
        linhas.append({"u": u, "periodos": periodos, "saldo": periodos[-1]["saldo"],
                       "colunas": [por_fech.get(f.id) for f in colunas], **venc})
    tot = {"positivo": sum(x["saldo"] for x in linhas if x["saldo"] > 0),
           "negativo": sum(x["saldo"] for x in linhas if x["saldo"] < 0),
           "vencido": sum(x["vencido"] for x in linhas), "breve": sum(x["breve"] for x in linhas)}
    return {"linhas": linhas, "colunas": colunas, "aberto_ini": ini, "aberto_fim": fim, "hoje": hoje,
            "tot": tot, "setor": sid}


def _pode(e) -> bool:
    return paises.e_brasil(e)   # banco de horas: só Brasil (no Paraguai, desligado até parecer jurídico)


@rota.get("/painel/fechamento/banco-horas")
def tela(request: Request, setor: str = "", u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    if not _pode(e):
        return ir("/painel/fechamento")
    dados = montar(db, e, setor) if e.controle == "banco" else None
    return render(request, "painel_banco_horas.html", u=u, e=e, aba="banco_horas", d=dados,
                  setores=setores.setores_da(db, e.id), setor=(dados or {}).get("setor", ""))


@rota.get("/painel/fechamento/banco-horas.xlsx")
def planilha(setor: str = "", u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    e = u.empresa
    if not _pode(e) or e.controle != "banco":
        return ir("/painel/fechamento/banco-horas")
    d = montar(db, e, setor)
    h = lambda m: round((m or 0) / 60, 2)  # noqa: E731  (horas decimais, para somar na planilha)
    wb = Workbook()
    ws = wb.active
    ws.title = "Saldo"
    cab = (["Funcionário", "Função"] + [f"Saldo em {f.fim:%d/%m/%Y}" for f in d["colunas"]]
           + ["Saldo atual (em aberto)", f"Vence em até {AVISO_DIAS} dias", "Vencido (pagar como extra)",
              "Próximo vencimento"])
    ws.append(cab)
    for li in d["linhas"]:
        ws.append([li["u"].nome, li["u"].cargo or ""] + [h(c) if c is not None else None for c in li["colunas"]]
                  + [h(li["saldo"]), h(li["breve"]), h(li["vencido"]),
                     li["proximo"].strftime("%d/%m/%Y") if li["proximo"] else ""])
    ws2 = wb.create_sheet("Histórico")
    ws2.append(["Funcionário", "Período", "Horas a mais", "Atrasos e saídas antes", "Ajustes", "Saldo anterior",
                "Saldo no fim", "Situação"])
    for li in d["linhas"]:
        for p in li["periodos"]:
            ws2.append([li["u"].nome, f"{p['inicio']:%d/%m/%Y} a {p['fim']:%d/%m/%Y}", h(p["extras"]),
                        h(-p["atrasos"]), h(p["ajustes"]), h(p["saldo_anterior"]), h(p["saldo"]),
                        "Em aberto" if p["aberto"] else "Fechado"])
    for planilha_ in (ws, ws2):
        for c in planilha_[1]:
            c.font = Font(bold=True)
        planilha_.freeze_panes = "B2"
        for col in planilha_.columns:
            planilha_.column_dimensions[col[0].column_letter].width = max(12, min(40, max(len(str(x.value or ""))
                                                                                      for x in col) + 2))
    ws.append([])
    ws.append([f"Valores em horas decimais (1,5 = 1h30). Prazo de compensação: {e.banco_meses} mês(es)."])
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="banco-de-horas-{d["hoje"]:%Y-%m-%d}.xlsx"'})
