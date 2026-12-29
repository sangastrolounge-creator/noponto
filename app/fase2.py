"""Fase 2: ausências (atestados, férias), feriados, banco de horas, fechamento do período
e folha de ponto com aceite do funcionário."""
import csv
import io
import re
import secrets
from datetime import date, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import apuracao, folha_aceite, paises, push, regras, setores
from . import db as banco
from .apuracao import MSG_FECHADO, TIPOS_AUSENCIA
from .core import (so_brasil, avisar, base_url, conferir_senha, da_empresa, data_iso, exigir_csrf, gestor_logado,
                   ip, ir, render, usuario_logado)
from .db import (PASTA_ANEXOS, Ajuste, AjusteBanco, Alerta, Ausencia, Fechamento,
                 FechamentoLinha, Feriado, Usuario, get_db)

rota = APIRouter()
CSRF = [Depends(exigir_csrf)]
BR = [Depends(so_brasil)]   # leis só do Brasil (core.so_brasil)
# tipo de arquivo aceito -> (extensão, começo do arquivo)
ANEXOS = {"image/jpeg": ("jpg", b"\xff\xd8"), "image/png": ("png", b"\x89PNG"),
          "image/webp": ("webp", b"RIFF"), "application/pdf": ("pdf", b"%PDF")}
MIME = {ext: mime for mime, (ext, _) in ANEXOS.items()}


async def guardar_anexo(empresa_id: int, arquivo: UploadFile | None) -> str:
    """Salva a foto/PDF do atestado e devolve o nome do arquivo ('' se não veio nada)."""
    if not arquivo or not arquivo.filename:
        return ""
    dados = await arquivo.read(5_000_001)
    if not dados:
        return ""
    tipo = ANEXOS.get((arquivo.content_type or "").lower())
    if len(dados) > 5_000_000:
        raise ValueError("O arquivo passa de 5 MB. Tire uma foto menor.")
    if not tipo or not dados.startswith(tipo[1]):
        raise ValueError("Envie uma foto (JPG ou PNG) ou um PDF.")
    pasta = PASTA_ANEXOS / str(empresa_id)
    pasta.mkdir(parents=True, exist_ok=True)
    nome = f"{secrets.token_hex(10)}.{tipo[0]}"
    (pasta / nome).write_bytes(dados)
    return nome


def datas_da_ausencia(inicio: str, fim: str) -> tuple[date, date] | None:
    ini = data_iso(inicio, None)
    ate = data_iso(fim, None) or ini
    if not ini or ate < ini or (ate - ini).days > 366:
        return None
    return ini, ate


def rotulo_ausencia(a: Ausencia) -> str:
    dias = f"{a.inicio:%d/%m/%Y}" if a.inicio == a.fim else f"{a.inicio:%d/%m} a {a.fim:%d/%m/%Y}"
    return f"{TIPOS_AUSENCIA.get(a.tipo, 'Ausência')} de {a.usuario.nome}, {dias}"


# ============================================================ ausências e feriados (gestor)
@rota.get("/painel/ausencias")
def ausencias(request: Request, ano: int = 0, u: Usuario = Depends(gestor_logado),
              db: Session = Depends(get_db)):
    e = u.empresa
    hoje = regras.hoje(e)
    ano = ano if 2020 <= ano <= 2100 else hoje.year
    lista = list(db.scalars(select(Ausencia).where(
        Ausencia.empresa_id == e.id, Ausencia.fim >= hoje - timedelta(days=120))
        .order_by(Ausencia.situacao != "pendente", Ausencia.inicio.desc()).limit(200)))
    feriados = list(db.scalars(select(Feriado).where(
        Feriado.empresa_id == e.id, Feriado.data.between(date(ano, 1, 1), date(ano, 12, 31)))
        .order_by(Feriado.data)))
    equipe = list(db.scalars(select(Usuario).where(
        Usuario.empresa_id == e.id, Usuario.ativo.is_(True)).order_by(Usuario.nome)))
    from . import ferias
    avisos_ferias = {a.id: ferias.conferir(db, a.usuario, a.inicio, a.fim, a.abono_dias or 0)
                     for a in lista if a.tipo == "ferias" and a.situacao == "pendente" and e.pais == "BR"}
    return render(request, "painel_ausencias.html", u=u, e=e, aba="ausencias", lista=lista,
                  feriados=feriados, equipe=equipe, hoje=hoje, ano=ano,
                  fechado=apuracao.fechado_ate(db, e), avisos_ferias=avisos_ferias,
                  **_ausencias_eua(db, e, lista))


def _ausencias_eua(db: Session, e, lista) -> dict:
    """EUA: saldos de sick leave/PTO e quanto cada pedido pendente vai usar."""
    if not paises.e_eua(e):
        return {}
    from .paises.us import pto
    return dict(saldos=pto.saldos(db, e.id),
                previstos={a.id: pto.minutos_previstos(db, a) for a in lista
                           if a.situacao == "pendente" and a.tipo in pto.DO_TIPO},
                DO_TIPO=pto.DO_TIPO)


@rota.post("/painel/ausencias", dependencies=CSRF)
async def ausencia_nova(request: Request, usuario_id: int = Form(...), tipo: str = Form(...),
                        inicio: str = Form(""), fim: str = Form(""), obs: str = Form(""),
                        anexo: UploadFile | None = File(None), volta: str = Form(""),
                        u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    f = da_empresa(db, Usuario, usuario_id, u)
    destino = volta if volta.startswith("/painel/ponto/ajuste") else "/painel/ausencias"
    datas = datas_da_ausencia(inicio, fim)
    if tipo not in TIPOS_AUSENCIA or not datas:
        avisar(request, "Confira o tipo e as datas (o fim não pode ser antes do início).", "erro")
        return ir(destino)
    if apuracao.esta_fechado(db, u.empresa, datas[0]):
        avisar(request, MSG_FECHADO, "erro")
        return ir(destino)
    try:
        arquivo = await guardar_anexo(u.empresa_id, anexo)
    except ValueError as ex:
        avisar(request, str(ex), "erro")
        return ir(destino)
    a = Ausencia(empresa_id=u.empresa_id, usuario_id=f.id, tipo=tipo, inicio=datas[0],
                 fim=datas[1], obs=obs.strip()[:300], anexo=arquivo, situacao="aprovado",
                 criado_por=u.nome, decidido_por=u.nome, criado_em=banco.agora())
    db.add(a)
    db.flush()
    regras.registrar(db, u.empresa_id, u.nome, "ausência lançada", rotulo_ausencia(a) + ".",
                     usuario_id=f.id, dia=a.inicio)
    db.commit()
    avisar(request, "Ausência lançada. Nesses dias o ponto não é cobrado.")
    return ir(destino)


@rota.post("/painel/ausencias/{aid}", dependencies=CSRF)
def ausencia_decidir(request: Request, tarefas_bg: BackgroundTasks, aid: int,
                     acao: str = Form(...), u: Usuario = Depends(gestor_logado),
                     db: Session = Depends(get_db)):
    a = da_empresa(db, Ausencia, aid, u)
    if apuracao.esta_fechado(db, u.empresa, a.inicio) and a.situacao == "aprovado":
        avisar(request, MSG_FECHADO, "erro")
        return ir("/painel/ausencias")
    rotulo = rotulo_ausencia(a)
    if acao == "remover":
        if a.anexo:
            (PASTA_ANEXOS / str(a.empresa_id) / a.anexo).unlink(missing_ok=True)
        db.delete(a)
        regras.registrar(db, u.empresa_id, u.nome, "ausência removida", rotulo + ".")
        avisar(request, "Ausência removida.")
    elif acao in ("aprovar", "recusar") and a.situacao == "pendente":
        if acao == "aprovar" and apuracao.esta_fechado(db, u.empresa, a.inicio):
            avisar(request, MSG_FECHADO, "erro")
            return ir("/painel/ausencias")
        a.situacao = "aprovado" if acao == "aprovar" else "recusado"
        a.decidido_por = u.nome
        regras.registrar(db, u.empresa_id, u.nome, f"ausência {a.situacao[:-1]}a", rotulo + ".")
        tarefas_bg.add_task(push.avisar_usuarios, [(
            a.usuario_id, ("Férias aprovadas" if acao == "aprovar" else "Férias recusadas")
            if a.tipo == "ferias" else "Atestado " + ("aceito" if acao == "aprovar" else "recusado"),
            f"O gestor {'aceitou' if acao == 'aprovar' else 'recusou'} o que você enviou.")])
        avisar(request, f"Pedido de {a.usuario.primeiro_nome} {a.situacao}.")
    db.commit()
    return ir("/painel/ausencias")


@rota.get("/anexo/{aid}")
def anexo(aid: int, u: Usuario = Depends(usuario_logado), db: Session = Depends(get_db)):
    a = db.get(Ausencia, aid)
    if (not a or a.empresa_id != u.empresa_id or not a.anexo
            or not (u.gestor or a.usuario_id == u.id)):
        return Response("Arquivo não encontrado.", 404)
    arquivo = PASTA_ANEXOS / str(a.empresa_id) / a.anexo
    if not arquivo.is_file():
        return Response("Arquivo não encontrado.", 404)
    return FileResponse(arquivo, media_type=MIME.get(a.anexo.rsplit(".", 1)[-1], "application/octet-stream"),
                        headers={"Cache-Control": "private, max-age=3600",
                                 "Content-Disposition": "inline"})


@rota.post("/painel/feriados", dependencies=CSRF)
def feriado_novo(request: Request, data: str = Form(""), nome: str = Form(""),
                 u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    d, nome = data_iso(data, None), nome.strip()[:80]
    if not d or not nome:
        avisar(request, "Informe a data e o nome do feriado.", "erro")
    elif apuracao.esta_fechado(db, u.empresa, d):
        avisar(request, MSG_FECHADO, "erro")
    elif db.scalar(select(Feriado.id).where(Feriado.empresa_id == u.empresa_id, Feriado.data == d)):
        avisar(request, "Já existe um feriado nessa data.", "erro")
    else:
        db.add(Feriado(empresa_id=u.empresa_id, data=d, nome=nome))
        db.commit()
        return ir(f"/painel/ausencias?ano={d.year}#feriados")
    return ir("/painel/ausencias#feriados")


@rota.post("/painel/feriados/nacionais", dependencies=CSRF)
def feriados_nacionais(request: Request, ano: int = Form(...),
                       u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    if not 2020 <= ano <= 2100:
        return ir("/painel/ausencias")
    ja = set(db.scalars(select(Feriado.data).where(Feriado.empresa_id == u.empresa_id)))
    n = 0
    for d, nome in paises.regras_de(u.empresa).feriados(ano):
        if d not in ja and not apuracao.esta_fechado(db, u.empresa, d):
            db.add(Feriado(empresa_id=u.empresa_id, data=d, nome=nome))
            n += 1
    db.commit()
    avisar(request, f"{n} feriado(s) nacional(is) de {ano} adicionado(s). "
                    "Acrescente os estaduais e municipais da sua cidade.")
    return ir(f"/painel/ausencias?ano={ano}#feriados")


@rota.post("/painel/feriados/{fid}/remover", dependencies=CSRF)
def feriado_remover(request: Request, fid: int, u: Usuario = Depends(gestor_logado),
                    db: Session = Depends(get_db)):
    f = da_empresa(db, Feriado, fid, u)
    if apuracao.esta_fechado(db, u.empresa, f.data):
        avisar(request, MSG_FECHADO, "erro")
    else:
        db.delete(f)
        db.commit()
    return ir(f"/painel/ausencias?ano={f.data.year}#feriados")


# ============================================================ fechamento e banco de horas
def periodo_sugerido(db: Session, e) -> tuple[date, date]:
    """Do início do período aberto até o fim do período do país (mês no Brasil, período de
    pagamento nos EUA), ou até hoje se ele ainda não acabou."""
    return paises.regras_de(e).periodo_sugerido(db, e)


def _do_setor(db: Session, e, resultado: list[dict], setor: str) -> tuple[list[dict], int, str]:
    """Só as pessoas do setor escolhido (o fechamento em si continua valendo para todos)."""
    sid = setores.ler_filtro(db, e.id, setor)
    nome = ("Sem setor" if sid == setores.SEM_SETOR else setores.nomes(db, e.id).get(sid, "")) if sid else ""
    return [r for r in resultado if setores.no_setor(r["u"], sid)], sid, nome


@rota.get("/painel/fechamento")
def fechamento(request: Request, de: str = "", ate: str = "", setor: str = "",
               u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    hoje = regras.hoje(e)
    sug = periodo_sugerido(db, e)
    ini, fim = data_iso(de, sug[0]), data_iso(ate, sug[1])
    if ini > fim or (fim - ini).days > 100:
        ini, fim = sug
    resultado, sid, _nome = _do_setor(db, e, paises.regras_de(e).apurar(db, e, ini, fim), setor)
    fechados = list(db.scalars(select(Fechamento).where(Fechamento.empresa_id == e.id)
                               .order_by(Fechamento.fim.desc()).limit(24)))
    limite = apuracao.fechado_ate(db, e)
    pendentes = (db.scalar(select(func.count()).select_from(Ajuste).where(
        Ajuste.empresa_id == e.id, Ajuste.situacao == "pendente",
        Ajuste.data.between(ini, fim))) or 0) + (db.scalar(
            select(func.count()).select_from(Ausencia).where(
                Ausencia.empresa_id == e.id, Ausencia.situacao == "pendente",
                Ausencia.inicio <= fim, Ausencia.fim >= ini)) or 0)
    motivo = None
    if fim >= hoje:
        motivo = "O período só pode ser fechado depois que o último dia terminar."
    elif limite and ini <= limite:
        motivo = f"O período começa antes de {limite:%d/%m/%Y}, que já está fechado."
    equipe = list(db.scalars(select(Usuario).where(
        Usuario.empresa_id == e.id, Usuario.ativo.is_(True)).order_by(Usuario.nome)))
    return render(request, "painel_fechamento.html", u=u, e=e, aba="fechamento", ini=ini,
                  fim=fim, resultado=resultado, fechados=fechados, motivo=motivo, hoje=hoje,
                  pendentes=pendentes, equipe=equipe, setores=setores.setores_da(db, e.id), setor=sid,
                  incompletos=sum(r["incompletos"] for r in resultado),
                  sem_escala=sum(r.get("sem_escala", 0) for r in resultado),
                  extra_sem_aut=sum(r.get("extra_sem_autorizacao", 0) for r in resultado))


@rota.post("/painel/fechamento", dependencies=CSRF)
def fechamento_criar(request: Request, tarefas_bg: BackgroundTasks, de: str = Form(""),
                     ate: str = Form(""), u: Usuario = Depends(gestor_logado),
                     db: Session = Depends(get_db)):
    e = u.empresa
    ini, fim = data_iso(de, None), data_iso(ate, None)
    limite = apuracao.fechado_ate(db, e)
    if not ini or not fim or ini > fim or (fim - ini).days > 100:
        avisar(request, "Confira as datas do período.", "erro")
    elif fim >= regras.hoje(e):
        avisar(request, "O período só pode ser fechado depois que o último dia terminar.", "erro")
    elif limite and ini <= limite:
        avisar(request, f"O período começa antes de {limite:%d/%m/%Y}, que já está fechado.", "erro")
    else:
        f = paises.regras_de(e).fechar(db, e, ini, fim, u.nome)
        regras.registrar(db, e.id, u.nome, "período fechado",
                         f"Ponto de {ini:%d/%m/%Y} a {fim:%d/%m/%Y} fechado, "
                         f"{len(f.linhas)} funcionário(s).")
        db.commit()
        if e.folha_conferencia:
            tarefas_bg.add_task(push.avisar_usuarios, [
                (l.usuario_id, "Folha de ponto para conferir",
                 f"Sua folha de {ini:%d/%m} a {fim:%d/%m} está pronta. Confira e assine.", f"/app/folha/{l.id}")
                for l in f.linhas])
            avisar(request, "Período fechado. Cada funcionário já pode conferir e assinar a folha no app.")
        else:
            avisar(request, "Período fechado.")
        return ir("/painel/fechamento")
    return ir(f"/painel/fechamento?de={de}&ate={ate}")


@rota.post("/painel/fechamento/{fid}/reabrir", dependencies=CSRF)
def fechamento_reabrir(request: Request, fid: int, u: Usuario = Depends(gestor_logado),
                       db: Session = Depends(get_db)):
    f = da_empresa(db, Fechamento, fid, u)
    if f.fim != apuracao.fechado_ate(db, u.empresa):
        avisar(request, "Só dá para reabrir o período fechado mais recente.", "erro")
        return ir("/painel/fechamento")
    from . import pagamento
    if pagamento.periodo_tem_folha_finalizada(db, f.id):
        avisar(request, "Este período já tem folha de pagamento finalizada. Desfaça a "
                        "finalização da folha (em Pagamento) antes de reabrir o ponto.", "erro")
        return ir("/painel/fechamento")
    pagamento.apagar_folhas_do_periodo(db, f.id)
    paises.regras_de(u.empresa).ao_reabrir(db, f)
    assinadas = sum(1 for l in f.linhas if l.aceite_em)
    regras.registrar(db, u.empresa_id, u.nome, "período reaberto",
                     f"Ponto de {f.inicio:%d/%m/%Y} a {f.fim:%d/%m/%Y} reaberto. "
                     f"{assinadas} assinatura(s) descartada(s).")
    ini, fim = f.inicio, f.fim
    db.delete(f)
    db.commit()
    avisar(request, "Período reaberto. As assinaturas dele foram descartadas; feche de novo depois de corrigir.")
    return ir(f"/painel/fechamento?de={ini}&ate={fim}")


@rota.get("/painel/fechamento/{fid}/planilha.csv")
def fechamento_csv(fid: int, u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    f = da_empresa(db, Fechamento, fid, u)
    if u.empresa.pais == "US":   # horas para o provedor de folha americano
        from .paises.us import telas as telas_us
        return telas_us.planilha_fechamento(u, f)
    banco_h = u.empresa.controle == "banco"
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=";")
    w.writerow(["Funcionário", "Função", "Período", "Horas previstas", "Horas trabalhadas",
                f"Extras em dia normal ({f.pct_normal}%)",
                f"Extras em folga/feriado ({f.pct_especial}%)",
                "Extras com acréscimo (em horas normais)",
                f"Horas noturnas (adicional de {f.pct_noturno}%)", "Atrasos e saídas antecipadas",
                "Faltas (dias)", "Faltas (horas)", "Dias de atestado/afastamento",
                "Ajustes manuais"] + (["Saldo anterior", "Saldo final do banco"] if banco_h else [])
               + ["Folha assinada em", "DSR descontado (dias)", "DSR descontado (horas)",
                  "DSR sobre horas extras (em horas normais)",
                  "Intervalo não concedido (art. 71, §4º, indenizatório)"])
    h = regras.fmt_min
    for l in sorted(f.linhas, key=lambda l: l.usuario.nome.lower()):
        w.writerow([l.usuario.nome, l.usuario.cargo, f"{f.inicio:%d/%m/%Y} a {f.fim:%d/%m/%Y}",
                    h(l.previsto), h(l.trabalhado), h(l.extra_normal), h(l.extra_especial),
                    h(apuracao.com_acrescimo(l.extra_normal, l.extra_especial,
                                             f.pct_normal, f.pct_especial)),
                    h(l.noturno), h(l.debito), l.faltas, h(l.falta_min), l.dias_ausencia,
                    apuracao.fmt_saldo(l.ajustes).replace("−", "-")]
                   + ([apuracao.fmt_saldo(l.saldo_anterior).replace("−", "-"),
                       apuracao.fmt_saldo(l.saldo_final).replace("−", "-")] if banco_h else [])
                   + [regras.para_local(u.empresa, l.aceite_em).strftime("%d/%m/%Y %H:%M")
                      if l.aceite_em else "não assinada",
                      l.dsr_perdidos, h(l.dsr_perdido_min), h(l.dsr_extras),
                      h(l.intervalo_suprimido)])
    return Response("﻿" + saida.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="fechamento-{f.inicio}-a-{f.fim}.csv"'})


def _alterdata(db: Session, u: Usuario, f) -> tuple[bytes, list[str]]:
    from .db import DadosRH
    from .paises import alterdata
    linhas = sorted(f.linhas, key=lambda l: l.usuario.nome.lower())
    rh = {r.usuario_id: r for r in db.scalars(select(DadosRH).where(DadosRH.empresa_id == u.empresa_id))}
    return alterdata.gerar(u.empresa, f, [(l, rh.get(l.usuario_id)) for l in linhas])


@rota.get("/painel/fechamento/{fid}/alterdata", dependencies=BR)
def fechamento_alterdata(fid: int, request: Request, u: Usuario = Depends(gestor_logado),
                         db: Session = Depends(get_db)):
    """Arquivo de movimento para importar no Alterdata DP (Folha -> Lançamento por Funcionário -> Importar)."""
    from .paises import alterdata
    f = da_empresa(db, Fechamento, fid, u)
    if not alterdata.configurado(u.empresa):
        avisar(request, "Cadastre os códigos do Alterdata em Configurações → Contador.", "erro")
        return ir("/painel/config#alterdata")
    arquivo, _ = _alterdata(db, u, f)
    return Response(arquivo, media_type="application/octet-stream",
                    headers={"Content-Disposition": 'attachment; filename="MOV.DP"'})


def _dominio(db: Session, u: Usuario, f) -> tuple[bytes, list[str]]:
    from .db import DadosRH
    from .paises import dominio
    linhas = sorted(f.linhas, key=lambda l: l.usuario.nome.lower())
    rh = {r.usuario_id: r for r in db.scalars(select(DadosRH).where(DadosRH.empresa_id == u.empresa_id))}
    return dominio.gerar(u.empresa, f, [(l, rh.get(l.usuario_id)) for l in linhas])


@rota.get("/painel/fechamento/{fid}/dominio", dependencies=BR)
def fechamento_dominio(fid: int, request: Request, u: Usuario = Depends(gestor_logado),
                       db: Session = Depends(get_db)):
    """Lançamentos para importar na Domínio Folha (Utilitários -> Importação -> de Arquivo Texto -> de Lançamentos)."""
    from .paises import dominio
    f = da_empresa(db, Fechamento, fid, u)
    if not dominio.configurado(u.empresa):
        avisar(request, "Cadastre as rubricas da Domínio em Configurações → Contador.", "erro")
        return ir("/painel/config#dominio")
    arquivo, sem_id = _dominio(db, u, f)
    if sem_id:
        avisar(request, "Ficaram fora do arquivo da Domínio, sem código no campo Matrícula: "
               + ", ".join(sem_id) + ".", "erro")
    return Response(arquivo, media_type="text/plain; charset=ascii",
                    headers={"Content-Disposition": f'attachment; filename="{dominio.nome_arquivo(f)}"'})


def _mastermaq(db: Session, u: Usuario, f) -> tuple[bytes, list[str]]:
    from .db import DadosRH
    from .paises import mastermaq
    linhas = sorted(f.linhas, key=lambda l: l.usuario.nome.lower())
    rh = {r.usuario_id: r for r in db.scalars(select(DadosRH).where(DadosRH.empresa_id == u.empresa_id))}
    return mastermaq.gerar(u.empresa, f, [(l, rh.get(l.usuario_id)) for l in linhas])


@rota.get("/painel/fechamento/{fid}/mastermaq", dependencies=BR)
def fechamento_mastermaq(fid: int, request: Request, u: Usuario = Depends(gestor_logado),
                         db: Session = Depends(get_db)):
    """PONTO.TXT para importar no MasterFolha / NG Folha da Mastermaq (Outros -> Importação, Modelo 1)."""
    from .paises import mastermaq
    f = da_empresa(db, Fechamento, fid, u)
    if not mastermaq.configurado(u.empresa):
        avisar(request, "Cadastre os eventos do MasterFolha em Configurações → Contador.", "erro")
        return ir("/painel/config#mastermaq")
    arquivo, sem_id = _mastermaq(db, u, f)
    if sem_id:
        avisar(request, "Ficaram fora do PONTO.TXT, sem código no campo Matrícula: " + ", ".join(sem_id) + ".",
               "erro")
    return Response(arquivo, media_type="text/plain; charset=ascii",
                    headers={"Content-Disposition": f'attachment; filename="{mastermaq.NOME_ARQUIVO}"'})


@rota.post("/painel/fechamento/{fid}/enviar-contador", dependencies=CSRF)
def fechamento_enviar_contador(fid: int, request: Request, tarefas_bg: BackgroundTasks,
                               u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    """Manda ao e-mail do contador a planilha do período fechado (faltas, DSR, extras...)."""
    import re as _re
    from . import email_envio
    e = u.empresa
    f = da_empresa(db, Fechamento, fid, u)
    if not e.contador_email:
        avisar(request, "Cadastre o e-mail do contador em Configurações → Contador.", "erro")
        return ir("/painel/config#contador")
    if not email_envio.configurado():
        avisar(request, "O envio de e-mail ainda não está configurado na plataforma.", "erro")
        return ir("/painel/fechamento")
    resp = fechamento_csv(f.id, u, db)
    nome = (_re.search(r'filename="([^"]+)"', resp.headers.get("content-disposition", ""))
            or [None, f"fechamento-{f.inicio}-a-{f.fim}.csv"])[1]
    linhas = sorted(f.linhas, key=lambda l: l.usuario.nome.lower())
    faltas = sum(l.faltas for l in linhas)
    dsr = sum(l.dsr_perdidos for l in linhas)
    texto = "\n".join([
        "Olá!",
        f"Segue a planilha do ponto de {f.inicio:%d/%m/%Y} a {f.fim:%d/%m/%Y} da empresa {e.nome}, "
        "para a folha de pagamento.",
        f"Funcionários: {len(linhas)}",
        f"Faltas no período: {faltas} dia(s)",
        f"DSR descontado: {dsr} dia(s)",
        "",
        "A planilha traz, por funcionário: horas previstas e trabalhadas, horas extras (dia normal e "
        "folga/feriado), noturnas, atrasos, faltas em dias e horas, atestados, DSR descontado, DSR sobre "
        "horas extras e intervalo não concedido.",
        "",
        f"Enviado por {u.nome} pelo {email_envio.plataforma()['nome']}. Responda este e-mail para falar com a empresa."])
    anexos = [(nome, resp.body, "text/csv")]
    from .paises import alterdata
    if paises.e_brasil(e) and alterdata.configurado(e):
        mov, sem_id = _alterdata(db, u, f)
        anexos.append(("MOV.DP", mov, "application/octet-stream"))
        texto += ("\n\nVai junto o arquivo MOV.DP para importar no Alterdata Departamento Pessoal: Folha → "
                  "Lançamento por Funcionário → Importar.")
        if sem_id:
            texto += "\nSem código nem PIS (lançar à mão): " + ", ".join(sem_id) + "."
    from .paises import dominio
    if paises.e_brasil(e) and dominio.configurado(e):
        lanc, sem_cod = _dominio(db, u, f)
        anexos.append((dominio.nome_arquivo(f), lanc, "text/plain"))
        texto += ("\n\nVai junto o arquivo de lançamentos para a Domínio Folha: Utilitários → Importação → "
                  "de Arquivo Texto → de Lançamentos. Horas em "
                  + ("horas decimais." if dominio.config(e)["unidade"] == "decimal" else "horas e minutos."))
        if sem_cod:
            texto += "\nSem código de empregado (lançar à mão): " + ", ".join(sem_cod) + "."
    from .paises import mastermaq
    if paises.e_brasil(e) and mastermaq.configurado(e):
        ponto, sem_cod = _mastermaq(db, u, f)
        anexos.append((mastermaq.NOME_ARQUIVO, ponto, "text/plain"))
        texto += ("\n\nVai junto o PONTO.TXT para o MasterFolha da Mastermaq (Outros → Importação, Modelo 1): "
                  "salve na pasta MFolha e importe. Faltas e DSR em dias; horas em "
                  + ("horas decimais." if mastermaq.config(e)["unidade"] == "decimal" else "horas e minutos."))
        if sem_cod:
            texto += "\nSem código de funcionário (lançar à mão): " + ", ".join(sem_cod) + "."
    tarefas_bg.add_task(email_envio.enviar_anexo, e.contador_email,
                        f"Ponto de {f.inicio:%d/%m/%Y} a {f.fim:%d/%m/%Y} — {e.nome}", texto,
                        anexos, u.email or "")
    regras.registrar(db, e.id, u.nome, "planilha enviada ao contador",
                     f"Planilha de {f.inicio:%d/%m/%Y} a {f.fim:%d/%m/%Y} enviada para {e.contador_email}.")
    db.commit()
    avisar(request, f"Planilha enviada para {e.contador_email}.")
    return ir("/painel/fechamento")


@rota.get("/painel/fechamento/resumo")
def fechamento_resumo(request: Request, de: str = "", ate: str = "", setor: str = "",
                      u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    """Resumo da folha de toda a equipe numa página só, para imprimir ou salvar em PDF."""
    e = u.empresa
    sug = periodo_sugerido(db, e)
    ini, fim = data_iso(de, sug[0]), data_iso(ate, sug[1])
    if ini > fim or (fim - ini).days > 100:
        ini, fim = sug
    resultado, sid, nome_setor = _do_setor(db, e, paises.regras_de(e).apurar(db, e, ini, fim), setor)
    fechado = db.scalar(select(Fechamento).where(
        Fechamento.empresa_id == e.id, Fechamento.inicio == ini, Fechamento.fim == fim))
    chaves = paises.regras_de(e).CHAVES_RESUMO
    total = {k: sum(r.get(k, 0) for r in resultado) for k in chaves}
    return render(request, "resumo.html", u=u, e=e, ini=ini, fim=fim, resultado=resultado,
                  total=total, fechado=fechado, emitido=regras.agora_local(e),
                  pn=fechado.pct_normal if fechado else e.pct_extra_normal,
                  pe=fechado.pct_especial if fechado else e.pct_extra_especial,
                  pnot=fechado.pct_noturno if fechado else e.pct_noturno,
                  volta=f"/painel/fechamento?de={ini}&ate={fim}" + (f"&setor={sid}" if sid else ""),
                  nome_setor=nome_setor)


@rota.get("/painel/fechamento/horas")
def fechamento_horas(request: Request, de: str = "", ate: str = "", setor: str = "",
                     u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    """Tabela curta para imprimir: extras, extras em folga/feriado, noturnas e faltas em horas."""
    e = u.empresa
    if e.pais != "BR":   # nos EUA o resumo já traz as horas no formato de lá
        return ir(f"/painel/fechamento/resumo?de={de}&ate={ate}")
    sug = periodo_sugerido(db, e)
    ini, fim = data_iso(de, sug[0]), data_iso(ate, sug[1])
    if ini > fim or (fim - ini).days > 100:
        ini, fim = sug
    resultado, sid, nome_setor = _do_setor(db, e, paises.regras_de(e).apurar(db, e, ini, fim), setor)
    fechado = db.scalar(select(Fechamento).where(
        Fechamento.empresa_id == e.id, Fechamento.inicio == ini, Fechamento.fim == fim))
    total = {k: sum(r[k] for r in resultado) for k in ("extra_normal", "extra_especial", "noturno", "falta_min")}
    return render(request, "fechamento_horas.html", u=u, e=e, ini=ini, fim=fim, resultado=resultado,
                  total=total, fechado=fechado, emitido=regras.agora_local(e),
                  pn=fechado.pct_normal if fechado else e.pct_extra_normal,
                  pe=fechado.pct_especial if fechado else e.pct_extra_especial,
                  pnot=fechado.pct_noturno if fechado else e.pct_noturno,
                  volta=f"/painel/fechamento?de={ini}&ate={fim}" + (f"&setor={sid}" if sid else ""),
                  nome_setor=nome_setor)


def linha_do_periodo(db: Session, usuario_id: int, ini: date, fim: date) -> FechamentoLinha | None:
    return db.scalar(select(FechamentoLinha).join(Fechamento).where(
        FechamentoLinha.usuario_id == usuario_id, Fechamento.inicio == ini, Fechamento.fim == fim))


DIAS_SEMANA = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")


def _hm(m: int | None, sinal: bool = False) -> str:
    """Minutos em HH:MM (como nas folhas de ponto impressas). sinal: '-' para negativo."""
    if m is None or (not m and not sinal):
        return ""
    neg = m < 0
    m = abs(int(m))
    txt = f"{m // 60:02d}:{m % 60:02d}"
    return ("-" + txt) if neg else txt


def dados_folha(db: Session, e, r: dict, ini: date, fim: date) -> dict:
    """Tudo o que a folha de ponto impressa mostra: empregador, colaborador, quadro de horários,
    as linhas do dia (pontos, trabalhadas, abono, previstas, extras, atrasos, noturnas, saldo) e os totais."""
    from .db import DadosRH, Local, Setor
    from .rep import fmt_doc
    u = r["u"]
    rh = db.scalar(select(DadosRH).where(DadosRH.usuario_id == u.id).execution_options(alcance_livre=True))
    local = db.get(Local, u.local_id) if u.local_id else None
    setor = db.get(Setor, u.setor_id) if u.setor_id else None
    nomes_locais = {x.id: x.nome for x in db.scalars(select(Local).where(Local.empresa_id == e.id))}
    principal = e.rep_local or "Principal"
    # Quadro de horários: o horário mais comum de cada dia da semana no período
    por_dia: dict[int, dict] = {}
    for d in r["dias"]:
        t = d["turno"]
        if not t or t.folga or not t.inicio or not t.fim:
            continue
        if t.intervalo_inicio and t.intervalo_min:
            h, mi = map(int, t.intervalo_inicio.split(":"))
            volta = (h * 60 + mi + t.intervalo_min) % 1440
            periodos = (f"{t.inicio} às {t.intervalo_inicio}", f"{volta // 60:02d}:{volta % 60:02d} às {t.fim}")
        else:
            periodos = (f"{t.inicio} às {t.fim}",)
        chave = (periodos, regras.minutos_turno(t), nomes_locais.get(t.local_id, ""))
        cont = por_dia.setdefault(d["dia"].weekday(), {})
        cont[chave] = cont.get(chave, 0) + 1
    quadro = []
    for wd in (6, 0, 1, 2, 3, 4, 5):   # domingo primeiro, como nas folhas impressas
        if wd in por_dia:
            (periodos, total, lugar), _ = max(por_dia[wd].items(), key=lambda x: x[1])
            quadro.append({"dia": DIAS_SEMANA[wd], "periodos": list(periodos) + [""] * (6 - len(periodos)),
                           "total": _hm(total), "local": lugar})
        else:
            quadro.append({"dia": DIAS_SEMANA[wd], "periodos": [""] * 6, "total": "", "local": "", "folga": True})
    linhas = []
    tot = dict(trabalhado=0, abono=0, previsto=0, extra=0, debito=0, noturno=0, saldo=0)
    for d in r["dias"]:
        t, aus, fer = d["turno"], d["ausencia"], d["feriado"]
        batidas = []
        for a, b in d["pares"]:
            par = []
            for x in (a, b):
                if x:
                    par.append(("(m)" if x.manual else "") + regras.para_local(e, x.momento).strftime("%H:%M"))
            batidas.append(" ".join(par) + " |")
        pontos = " ".join(batidas)
        abono = 0
        if d["falta"] and not (aus and aus.tipo == "suspensao"):
            pontos = "FALTA NÃO JUSTIFICADA"
        elif aus:
            rotulo = TIPOS_AUSENCIA.get(aus.tipo, "Ausência").upper()
            pontos = (pontos + f" ({rotulo})") if pontos else rotulo
            if aus.tipo != "suspensao" and t and not t.folga and not fer:
                abono = regras.minutos_turno(t)
        elif fer:
            pontos = (pontos + f" (FERIADO: {fer})") if pontos else f"FERIADO: {fer}"
        elif t and t.folga and not pontos:
            pontos = "FOLGA"
        elif not pontos:
            pontos = "-"
        previsto = d["previsto"]
        saldo = d["extra"] - d["debito"] - (previsto if d["falta"] else 0)
        linhas.append({"data": d["dia"].strftime("%d/%m"), "semana": DIAS_SEMANA[d["dia"].weekday()],
                       "pontos": pontos, "trabalhado": _hm(d["trabalhado"]), "abono": _hm(abono),
                       "previsto": _hm(previsto), "extra": _hm(d["extra"]), "debito": _hm(d["debito"]),
                       "noturno": _hm(d["noturno"]), "saldo": _hm(saldo) if (saldo or previsto or d["trabalhado"]) else "",
                       "negativo": saldo < 0, "positivo": saldo > 0, "descanso": d["especial"] and not d["trabalhado"],
                       "falta": d["falta"], "marcas": d["marcas"], "manual": any(x and x.manual for p in d["pares"] for x in p)})
        for k, v in (("trabalhado", d["trabalhado"]), ("abono", abono), ("previsto", previsto),
                     ("extra", d["extra"]), ("debito", d["debito"]), ("noturno", d["noturno"]), ("saldo", saldo)):
            tot[k] += v
    return {
        "empregador": {"nome": e.nome, "doc": fmt_doc(e.cpf_cnpj), "endereco": e.endereco,
                       "local": local.nome if local else principal},
        "colaborador": {"nome": u.nome, "cpf": fmt_doc(rh.cpf) if rh and rh.cpf else "",
                        "codigo": (rh.matricula if rh and rh.matricula else f"{u.id:06d}"),
                        "admissao": u.data_admissao.strftime("%d/%m/%Y") if u.data_admissao else "",
                        "ctps": rh.ctps_numero if rh else "", "serie": rh.ctps_serie if rh else "",
                        "cargo": u.cargo or "", "centro": (rh.centro_custo if rh and rh.centro_custo else
                                                          (setor.nome if setor else ""))},
        "quadro": quadro, "linhas": linhas,
        "tot": {k: _hm(v, sinal=(k == "saldo")) or ("00:00" if k != "saldo" else "00:00") for k, v in tot.items()},
        "saldo_negativo": tot["saldo"] < 0, "trab_abono": _hm(tot["trabalhado"] + tot["abono"]) or "00:00",
        "manual": any(x["manual"] for x in linhas),
    }


@rota.get("/painel/folha")
def folha(request: Request, fid: int = Query(0, alias="func"), de: str = "", ate: str = "",
          u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    e = u.empresa
    f = da_empresa(db, Usuario, fid, u)
    sug = periodo_sugerido(db, e)
    ini, fim = data_iso(de, sug[0]), data_iso(ate, sug[1])
    if ini > fim or (fim - ini).days > 100:
        ini, fim = sug
    r = paises.regras_de(e).apurar(db, e, ini, fim, f.id)
    if not r:
        avisar(request, f"{f.primeiro_nome} não tem escala nem batidas nesse período.", "erro")
        return ir(f"/painel/fechamento?de={ini}&ate={fim}")
    from . import email_envio
    from .fase3 import zap
    linha = linha_do_periodo(db, f.id, ini, fim)
    return render(request, "folha.html", u=u, e=e, r=r[0], ini=ini, fim=fim,
                  linha=linha, modo="gestor", confere=folha_aceite.confere(db, linha),
                  codigo=folha_aceite.mostrar(linha.aceite_codigo if linha else ""),
                  volta=f"/painel/fechamento?de={ini}&ate={fim}",
                  fp=dados_folha(db, e, r[0], ini, fim), emitido=regras.agora_local(e), hm=_hm,
                  zap_folha=zap(f.celular, _mensagem_folha(request, e, f, r[0], ini, fim, linha)),
                  email_ok=bool(f.email) and email_envio.configurado())


def _mensagem_folha(request: Request, e, f: Usuario, r: dict, ini: date, fim: date, linha) -> str:
    """Texto que vai para o colaborador (WhatsApp e e-mail): o resumo do período e o link do app."""
    from .core import plataforma
    link = base_url(request) + (f"/app/folha/{linha.id}" if linha else "/app/folha")
    saldo = (r["saldo_final"] if e.controle == "banco"   # sem banco: com as faltas e o DSR descontado
             else r["saldo_periodo"] - r.get("falta_min", 0) - r.get("dsr_perdido_min", 0))
    linhas = [f"Olá, {f.primeiro_nome}! Sua folha de ponto de {ini:%d/%m/%Y} a {fim:%d/%m/%Y} ({e.nome}):",
              f"Horas trabalhadas: {_hm(r['trabalhado']) or '00:00'}",
              f"Horas previstas: {_hm(r['previsto']) or '00:00'}",
              f"Horas extras: {_hm(r['extra_normal'] + r['extra_especial']) or '00:00'}",
              f"Faltas: {r['faltas']}",
              f"Saldo{' do banco de horas' if e.controle == 'banco' else ''}: {_hm(saldo, True)}"]
    if linha and not linha.aceite_em:
        linhas.append(f"Confira e assine no {plataforma()['nome']}: {link}")
    else:
        linhas.append(f"Veja os detalhes no {plataforma()['nome']}: {link}")
    return "\n".join(linhas)


@rota.post("/painel/folha/email", dependencies=CSRF)
def folha_email(request: Request, tarefas_bg: BackgroundTasks, fid: int = Form(0, alias="func"),
                de: str = Form(""), ate: str = Form(""), u: Usuario = Depends(gestor_logado),
                db: Session = Depends(get_db)):
    """Manda ao colaborador, por e-mail, o resumo da folha e o link para conferir e assinar."""
    from . import email_envio
    e = u.empresa
    f = da_empresa(db, Usuario, fid, u)
    sug = periodo_sugerido(db, e)
    ini, fim = data_iso(de, sug[0]), data_iso(ate, sug[1])
    volta = f"/painel/folha?func={f.id}&de={ini}&ate={fim}"
    if not f.email:
        avisar(request, f"{f.primeiro_nome} não tem e-mail na ficha.", "erro")
        return ir(volta)
    if not email_envio.configurado():
        avisar(request, "O envio de e-mail ainda não está configurado na plataforma.", "erro")
        return ir(volta)
    r = paises.regras_de(e).apurar(db, e, ini, fim, f.id)
    if not r:
        return ir(volta)
    texto = _mensagem_folha(request, e, f, r[0], ini, fim, linha_do_periodo(db, f.id, ini, fim))
    tarefas_bg.add_task(email_envio.enviar, f.email,
                        f"Folha de ponto de {ini:%d/%m/%Y} a {fim:%d/%m/%Y} — {e.nome}", texto)
    regras.registrar(db, e.id, u.nome, "folha enviada",
                     f"Folha de {f.nome} ({ini:%d/%m/%Y} a {fim:%d/%m/%Y}) enviada por e-mail.")
    db.commit()
    avisar(request, f"Folha enviada para {f.email}.")
    return ir(volta)


HORAS_RE = re.compile(r"^(\d{1,3}):([0-5]\d)$")


@rota.post("/painel/banco", dependencies=CSRF)
def banco_ajuste(request: Request, usuario_id: int = Form(...), data: str = Form(""),
                 sentido: str = Form("credito"), horas: str = Form(""), motivo: str = Form(""),
                 volta: str = Form("/painel/fechamento"),
                 u: Usuario = Depends(gestor_logado), db: Session = Depends(get_db)):
    f = da_empresa(db, Usuario, usuario_id, u)
    volta = volta if volta.startswith("/painel/fechamento") else "/painel/fechamento"
    d, m, motivo = data_iso(data, None), HORAS_RE.match(horas.strip()), motivo.strip()[:200]
    minutos = int(m.group(1)) * 60 + int(m.group(2)) if m else 0
    if not d or not minutos or len(motivo) < 3 or sentido not in ("credito", "debito"):
        avisar(request, "Informe a data, as horas no formato 2:30 e o motivo.", "erro")
    elif d > regras.hoje(u.empresa):
        avisar(request, "A data do ajuste não pode ser no futuro.", "erro")
    elif apuracao.esta_fechado(db, u.empresa, d):
        avisar(request, MSG_FECHADO, "erro")
    else:
        minutos = minutos if sentido == "credito" else -minutos
        db.add(AjusteBanco(empresa_id=u.empresa_id, usuario_id=f.id, data=d, minutos=minutos,
                           motivo=motivo, autor=u.nome, criado_em=banco.agora()))
        regras.registrar(db, u.empresa_id, u.nome, "ajuste no banco de horas",
                         f"{apuracao.fmt_saldo(minutos)} para {f.nome} em {d:%d/%m/%Y}. Motivo: {motivo}")
        db.commit()
        avisar(request, f"Ajuste de {apuracao.fmt_saldo(minutos)} lançado para {f.primeiro_nome}.")
    return ir(volta)


# ============================================================ funcionário: folha e atestado
@rota.get("/app/folha")
def app_folha(request: Request, u: Usuario = Depends(usuario_logado),
              db: Session = Depends(get_db)):
    e = u.empresa
    ini, fim = paises.regras_de(e).periodo_aberto(db, e)
    r = paises.regras_de(e).apurar(db, e, ini, fim, u.id)
    linhas = list(db.scalars(select(FechamentoLinha).join(Fechamento).where(
        FechamentoLinha.usuario_id == u.id).order_by(Fechamento.fim.desc()).limit(24)))
    from . import pagamento
    return render(request, "app_folha.html", u=u, e=e, aba="folha", ini=ini, fim=fim,
                  r=r[0] if r else None, linhas=linhas,
                  holerites=pagamento.holerites_do_funcionario(db, u))


def _minha_linha(db: Session, lid: int, u: Usuario) -> FechamentoLinha:
    linha = db.get(FechamentoLinha, lid)
    if not linha or linha.usuario_id != u.id:
        from .core import Redirecionar
        raise Redirecionar("/app/folha")
    return linha


@rota.get("/app/folha/{lid}")
def app_folha_ver(request: Request, lid: int, u: Usuario = Depends(usuario_logado),
                  db: Session = Depends(get_db)):
    linha = _minha_linha(db, lid, u)
    f = linha.fechamento
    r = paises.regras_de(u.empresa).apurar(db, u.empresa, f.inicio, f.fim, u.id)
    if not r:
        return ir("/app/folha")
    return render(request, "folha.html", u=u, e=u.empresa, r=r[0], ini=f.inicio, fim=f.fim,
                  linha=linha, modo="app", volta="/app/folha", confere=folha_aceite.confere(db, linha),
                  codigo=folha_aceite.mostrar(linha.aceite_codigo),
                  dias_periodo=[f.inicio + timedelta(days=i) for i in range((f.fim - f.inicio).days + 1)],
                  fp=dados_folha(db, u.empresa, r[0], f.inicio, f.fim), emitido=regras.agora_local(u.empresa),
                  hm=_hm)


@rota.post("/app/folha/{lid}", dependencies=CSRF)
def app_folha_assinar(request: Request, lid: int, acao: str = Form(...),
                      senha: str = Form(""), texto: str = Form(""), dia: str = Form(""),
                      u: Usuario = Depends(usuario_logado), db: Session = Depends(get_db)):
    linha = _minha_linha(db, lid, u)
    f = linha.fechamento
    if linha.aceite_em:
        return ir(f"/app/folha/{lid}")
    if acao == "aceitar":
        if not conferir_senha(senha, u.senha_hash):
            avisar(request, "Senha incorreta. A assinatura não foi registrada.", "erro")
            return ir(f"/app/folha/{lid}")
        linha.aceite_em, linha.aceite_ip = banco.agora(), ip(request)[:60]
        linha.aceite_aparelho = folha_aceite.aparelho(request)
        linha.aceite_codigo = folha_aceite.codigo(db, linha)
        regras.registrar(db, u.empresa_id, u.nome, "folha assinada",
                         f"Assinou a folha de {f.inicio:%d/%m/%Y} a {f.fim:%d/%m/%Y} "
                         f"(código {folha_aceite.mostrar(linha.aceite_codigo)}).")
        avisar(request, "Folha assinada. Obrigado!")
    elif acao == "contestar" and len(texto.strip()) >= 5:
        d = data_iso(dia, None)
        linha.contestacao = texto.strip()[:500]
        linha.contestacao_dia = d if d and f.inicio <= d <= f.fim else None
        linha.contestacao_em = banco.agora()
        linha.resposta, linha.resposta_por, linha.resposta_em = "", "", None   # pedido novo: aguarda resposta
        quando = f" (dia {linha.contestacao_dia:%d/%m})" if linha.contestacao_dia else ""
        db.add(Alerta(empresa_id=u.empresa_id, usuario_id=u.id, tipo="folha",
                      criado_em=banco.agora(),
                      texto=f"{u.nome} não concordou com a folha de {f.inicio:%d/%m} a "
                            f"{f.fim:%d/%m}{quando}: {linha.contestacao[:150]}"))
        regras.registrar(db, u.empresa_id, u.nome, "revisão da folha pedida",
                         f"Pediu revisão da folha de {f.inicio:%d/%m/%Y} a {f.fim:%d/%m/%Y}{quando}.")
        avisar(request, "Pedido de revisão enviado ao gestor.")
    else:
        avisar(request, "Escreva o que está errado na folha.", "erro")
    db.commit()
    return ir(f"/app/folha/{lid}")


@rota.post("/app/ausencias", dependencies=CSRF)
async def app_ausencia(request: Request, tarefas_bg: BackgroundTasks, tipo: str = Form("atestado"),
                       inicio: str = Form(""), fim: str = Form(""), obs: str = Form(""),
                       anexo: UploadFile | None = File(None),
                       u: Usuario = Depends(usuario_logado), db: Session = Depends(get_db)):
    e = u.empresa
    datas = datas_da_ausencia(inicio, fim)
    erro = None
    if tipo not in paises.regras_de(e).TIPOS_PEDIDO_AUSENCIA or not datas:
        erro = "Confira as datas (o último dia não pode ser antes do primeiro)."
    elif apuracao.esta_fechado(db, e, datas[0]):
        erro = "Esses dias já estão num período de ponto fechado. Fale com o gestor."
    elif (db.scalar(select(func.count()).select_from(Ausencia).where(
            Ausencia.usuario_id == u.id, Ausencia.situacao == "pendente")) or 0) >= 5:
        erro = "Você já tem 5 envios aguardando resposta."
    arquivo = ""
    if not erro:
        try:
            arquivo = await guardar_anexo(e.id, anexo)
        except ValueError as ex:
            erro = str(ex)
    if not erro and tipo == "atestado" and not arquivo and not (e.pais == "US" and e.sick_por_horas):
        erro = "Anexe a foto do atestado."
    if erro:
        avisar(request, erro, "erro")
        return ir("/app/ajustes")
    a = Ausencia(empresa_id=e.id, usuario_id=u.id, tipo=tipo, inicio=datas[0], fim=datas[1],
                 obs=obs.strip()[:300], anexo=arquivo, situacao="pendente", criado_por=u.nome,
                 criado_em=banco.agora())
    alerta = Alerta(empresa_id=e.id, usuario_id=u.id, tipo="ausencia", criado_em=banco.agora(),
                    texto=f"{u.nome} enviou {TIPOS_AUSENCIA[tipo].lower()} de "
                          f"{datas[0]:%d/%m} a {datas[1]:%d/%m} para você conferir.")
    db.add_all([a, alerta])
    db.commit()
    tarefas_bg.add_task(push.avisar_alertas, [alerta.id])
    avisar(request, "Enviado ao gestor. Você será avisado da resposta.")
    return ir("/app/ajustes")
