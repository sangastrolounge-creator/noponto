"""Relatório mensal para o REOP (Resolução MTESS 462/2026) e horas do mês para o contador, no Paraguai.

Uma planilha .xlsx por empresa e por mês, em espanhol, com três abas:
- "Libro REOP": por funcionário, os dados que a empresa confirma todo mês no REOP: documento,
  admissão, salário, jornada pactada (a da escala do mês) e horário, férias concedidas e pendentes,
  aguinaldo acumulado no ano.
- "Control de jornada": jornada da escala x horas das marcações, com o que não bate (o MTESS compara
  a jornada declarada com as marcações). Confira antes de confirmar no REOP.
- "Horas del mes": horas normais, extras a 50% e a 100%, noturnas e faltas, para o contador.

O formato de carga do REOP (manual ou arquivo) ainda está a confirmar: a planilha serve de base para
digitar ou adaptar. A confirmação no REOP continua sendo feita pela empresa."""
import io
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...core import gestor_logado
from ...db import Ausencia, DadosRH, Feriado, MotivoExtra, Turno, Usuario, get_db

rota = APIRouter()
DIFERENCA_PCT = 10    # jornada das marcações x da escala: acima disto, a linha é destacada


def _h(m: int) -> str:
    m = int(m or 0)
    return f"{m // 60}:{m % 60:02d}"


def mes_de(texto: str, hoje: date) -> tuple[date, date]:
    """'2027-01' -> (1º/01, 31/01). Inválido: o mês passado."""
    try:
        a, m = (int(x) for x in texto.split("-")[:2])
        ini = date(a, m, 1)
    except (ValueError, AttributeError):
        ini = (hoje.replace(day=1) - timedelta(days=1)).replace(day=1)
    fim = (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return ini, fim


def jornada_da_escala(turnos: list) -> tuple[int, str]:
    """(minutos por semana em média, horário mais comum) dos turnos do mês."""
    from ... import regras
    dias = [t for t in turnos if not t.folga and t.inicio and t.fim]
    if not dias:
        return 0, ""
    semanas = max(1, len({t.data - timedelta(days=t.data.weekday()) for t in dias}))
    total = sum(regras.minutos_turno(t) for t in dias)
    horarios: dict[str, int] = {}
    for t in dias:
        h = f"{t.inicio}–{t.fim}"
        horarios[h] = horarios.get(h, 0) + 1
    return round(total / semanas), max(horarios, key=horarios.get)


def dados(db: Session, e, ini: date, fim: date) -> list[dict]:
    """Linhas do relatório: uma por funcionário com movimento ou ativo na escala."""
    from . import apurar, ferias
    rh = {r.usuario_id: r for r in db.scalars(select(DadosRH).where(DadosRH.empresa_id == e.id))}
    feriados = {f.data for f in db.scalars(select(Feriado).where(Feriado.empresa_id == e.id))}
    turnos: dict[int, list] = {}
    for t in db.scalars(select(Turno).where(Turno.empresa_id == e.id, Turno.data.between(ini, fim))):
        turnos.setdefault(t.usuario_id, []).append(t)
    motivos: dict[int, list[str]] = {}
    for m in db.scalars(select(MotivoExtra).where(MotivoExtra.empresa_id == e.id, MotivoExtra.dia.between(ini, fim))
                        .order_by(MotivoExtra.dia)):
        motivos.setdefault(m.usuario_id, []).append(f"{m.dia:%d/%m}: {m.texto}")
    linhas = []
    for r in apurar(db, e, ini, fim):
        u: Usuario = r["u"]
        if u.papel != "funcionario":
            continue
        d = rh.get(u.id)
        jornada, horario = jornada_da_escala(turnos.get(u.id, []))
        semanas = max(1, ((fim - ini).days + 1) / 7)
        marcada = round(r["trabalhado"] / semanas)
        dif = (abs(marcada - jornada) * 100 / jornada) if jornada else 0
        usados_mes = sum(ferias.dias_uteis(max(a.inicio, ini), min(a.fim, fim), feriados)
                         for a in db.scalars(select(Ausencia).where(
                             Ausencia.usuario_id == u.id, Ausencia.tipo == "ferias", Ausencia.situacao == "aprovado",
                             Ausencia.inicio <= fim, Ausencia.fim >= ini)))
        pendentes = None
        if u.data_admissao:
            usados = sum(ferias.dias_uteis(a.inicio, a.fim, feriados) for a in db.scalars(select(Ausencia).where(
                Ausencia.usuario_id == u.id, Ausencia.tipo == "ferias", Ausencia.situacao == "aprovado",
                Ausencia.inicio <= fim)))
            pendentes = sum(p["falta"] for p in ferias.saldo(u.data_admissao, fim, usados))
        linhas.append({
            "u": u, "documento": (d.rg_numero if d else "") or "", "matricula": (d.matricula if d else "") or "",
            "admissao": u.data_admissao, "salario": (u.salario_centavos or 0) // 100,
            "jornada": jornada, "horario": horario, "marcada": marcada,
            "confere": not jornada or dif <= DIFERENCA_PCT, "ferias_mes": usados_mes, "ferias_pendentes": pendentes,
            "aguinaldo": ferias.aguinaldo(u.salario_centavos or 0, u.data_admissao, u.desligado_em, fim.year, fim) // 100,
            "motivos": "; ".join(motivos.get(u.id, [])), "r": r})
    return linhas


def planilha(db: Session, e, ini: date, fim: date) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    linhas = dados(db, e, ini, fim)
    wb = Workbook()
    negrito, alerta = Font(bold=True), PatternFill("solid", fgColor="F9EEDA")
    periodo = f"{ini:%m/%Y}"

    ws = wb.active
    ws.title = "Libro REOP"
    ws.append([f"{e.nome} — Libro laboral {periodo}"])
    ws.append(["Nombre", "Cédula", "Legajo", "Fecha de ingreso", "Salario mensual (₲)", "Jornada pactada (h/sem)",
               "Horario", "Vacaciones en el mes (días)", "Vacaciones pendientes (días)", "Aguinaldo acumulado (₲)"])
    for x in linhas:
        ws.append([x["u"].nome, x["documento"], x["matricula"],
                   x["admissao"].strftime("%d/%m/%Y") if x["admissao"] else "", x["salario"], _h(x["jornada"]),
                   x["horario"], x["ferias_mes"], "" if x["ferias_pendentes"] is None else x["ferias_pendentes"],
                   x["aguinaldo"]])

    wc = wb.create_sheet("Control de jornada")
    wc.append([f"Jornada de la escala x marcaciones — {periodo} (diferencia mayor a {DIFERENCA_PCT}% resaltada)"])
    wc.append(["Nombre", "Jornada pactada (h/sem)", "Marcaciones (h/sem)", "Coincide"])
    for x in linhas:
        wc.append([x["u"].nome, _h(x["jornada"]), _h(x["marcada"]), "sí" if x["confere"] else "revisar"])
        if not x["confere"]:
            for c in wc[wc.max_row]:
                c.fill = alerta

    wh = wb.create_sheet("Horas del mes")
    wh.append([f"Horas del mes — {periodo}"])
    wh.append(["Nombre", "Trabajadas", "Normales", "Extras 50%", "Extras 100% (feriado)", "Nocturnas",
               "Faltas (días)", "Faltas (horas)", "Atrasos", "Horas extras en 3+ semanas",
               "Motivos de las horas extras"])
    for x in linhas:
        r = x["r"]
        wh.append([x["u"].nome, _h(r["trabalhado"]), _h(r["regular"]), _h(r["extra_normal"]), _h(r["extra_especial"]),
                   _h(r["noturno"]), r["faltas"], _h(r["falta_min"]), _h(r["debito"]),
                   "sí" if r.get("extra_recorrente") else "", x["motivos"]])
    for hoja in (ws, wc, wh):
        hoja["A1"].font = negrito
        for c in hoja[2]:
            c.font = negrito
        hoja.column_dimensions["A"].width = 28
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


@rota.get("/painel/reop.xlsx")
def reop_xlsx(request: Request, mes: str = "", u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    """Planilha do mês para o REOP e o contador (só empresas do Paraguai)."""
    from ... import regras
    e = u.empresa
    if (e.pais or "BR") != "PY":
        raise HTTPException(404)
    ini, fim = mes_de(mes, regras.hoje(e))
    return Response(planilha(db, e, ini, fim),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="reop-{ini:%Y-%m}.xlsx"'})
