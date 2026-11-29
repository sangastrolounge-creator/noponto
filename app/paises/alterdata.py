"""Arquivo de movimento do Alterdata Departamento Pessoal (Folha -> Lançamento por Funcionário -> Importar).

Layout de largura fixa, 128 posições por linha, uma linha por evento de cada funcionário (manual da Alterdata,
"Como importar arquivo de movimento em Lançamento por funcionários"):
  1-6 sequencial | 7-11 código da empresa | 12-17 referência 1 (DDMMAA) | 18-23 referência 2 (DDMMAA)
  24-29 faltas em minutos | 30-35 horas trabalhadas | 36-37 dias úteis | 38-40 código do evento
  41-54 valor do evento (14 posições, 2 decimais implícitos) | 55-60 código do funcionário | 61 processo (M)
  62-75 CNPJ/CPF da empresa | 76-86 PIS | 87-90 departamento | 91-124 plano de saúde (zeros) | 125-128 S/N

Os códigos dos eventos (rubricas) são de cada empresa no Alterdata: o gestor cadastra com o contador em
Configurações -> Contador. Se a empresa tem CNPJ e o funcionário tem PIS, o Alterdata acha pelos dois; senão usa o
código da empresa e o código do funcionário (o campo Matrícula da ficha). A referência vai sempre do dia 1 ao último
dia do mês, como o Alterdata pede. Por padrão o valor vai em minutos (como o Ponto Alterdata exporta); dá para
trocar por horas decimais se as rubricas do escritório estiverem em horas.
Este módulo não aparece nas telas por si: os textos de tela ficam em fase2.py e nos templates."""
import calendar
import json
import re
from datetime import date

# chave -> (campo da linha do fechamento, nome para a tela)
EVENTOS = {
    "extra_normal": ("extra_normal", "Horas extras em dia normal"),
    "extra_especial": ("extra_especial", "Horas extras em folga ou feriado"),
    "noturno": ("noturno", "Adicional noturno (horas)"),
    "falta": ("falta_min", "Faltas (horas)"),
    "dsr": ("dsr_perdido_min", "DSR descontado (horas)"),
    "atraso": ("debito", "Atrasos e saídas antecipadas"),
    "dsr_extras": ("dsr_extras", "DSR sobre horas extras"),
    "intervalo": ("intervalo_suprimido", "Intervalo não concedido (art. 71)"),
}
UNIDADES = ("min", "hora")


def config(e) -> dict:
    try:
        c = json.loads(e.alterdata or "{}")
    except (ValueError, TypeError):
        c = {}
    ev = c.get("eventos") or {}
    return {"empresa": str(c.get("empresa") or ""), "departamento": str(c.get("departamento") or "1"),
            "unidade": c.get("unidade") if c.get("unidade") in UNIDADES else "min",
            "eventos": {k: str(ev.get(k) or "") for k in EVENTOS}}


def configurado(e) -> bool:
    c = config(e)
    return bool(c["empresa"]) and any(c["eventos"].values())


def limpar(empresa: str, departamento: str, unidade: str, eventos: dict) -> tuple[dict | None, str]:
    """Confere o que o gestor digitou. Devolve (config, erro)."""
    so = lambda v, n: re.sub(r"\D", "", str(v or ""))[:n]   # noqa: E731
    emp, dep = so(empresa, 5), so(departamento, 4) or "1"
    evs = {k: so(eventos.get(k), 3) for k in EVENTOS}
    if (empresa or "").strip() and not emp:
        return None, "Código da empresa no Alterdata: só números."
    usados = [v for v in evs.values() if v]
    if len(usados) != len(set(usados)):
        return None, "Dois itens estão com o mesmo código de evento."
    return {"empresa": emp, "departamento": dep, "unidade": unidade if unidade in UNIDADES else "min",
            "eventos": evs}, ""


def _num(v, n: int) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    return (d or "0")[-n:].rjust(n, "0")


def _valor(minutos: int, unidade: str) -> str:
    """14 posições com 2 decimais implícitos: 90 min -> 9000 (minutos) ou 150 (1,50 hora)."""
    cent = round(minutos * 100) if unidade == "min" else round(minutos * 100 / 60)
    return str(max(0, cent)).rjust(14, "0")[-14:]


def codigo_funcionario(rh) -> str:
    m = re.sub(r"\D", "", (rh.matricula if rh else "") or "")
    return m if m and len(m) <= 6 else ""


def gerar(e, f, linhas_rh: list[tuple]) -> tuple[bytes, list[str]]:
    """linhas_rh: [(linha do fechamento, DadosRH ou None)]. Devolve (arquivo, nomes sem identificação)."""
    c = config(e)
    ref = f.fim
    r1 = date(ref.year, ref.month, 1)
    r2 = date(ref.year, ref.month, calendar.monthrange(ref.year, ref.month)[1])
    cnpj = _num(e.cpf_cnpj, 14)
    saida, sem_id, seq = [], [], 0
    for ln, rh in linhas_rh:
        cod = codigo_funcionario(rh)
        pis = re.sub(r"\D", "", (rh.pis if rh else "") or "")
        if not cod and not (pis and int(cnpj)):
            sem_id.append(ln.usuario.nome)
        for chave, (campo, _) in EVENTOS.items():
            evento = c["eventos"][chave]
            minutos = int(getattr(ln, campo) or 0)
            if not evento or minutos <= 0:
                continue
            seq += 1
            reg = (_num(seq, 6) + _num(c["empresa"], 5) + r1.strftime("%d%m%y") + r2.strftime("%d%m%y")
                   + "0" * 6 + "0" * 6 + "00" + _num(evento, 3) + _valor(minutos, c["unidade"])
                   + _num(cod, 6) + "M" + cnpj + _num(pis, 11) + _num(c["departamento"], 4)
                   + "0" * 14 + "0" * 4 + "0" * 5 + "0" * 11 + "NNNN")
            assert len(reg) == 128, len(reg)
            saida.append(reg)
    return ("\r\n".join(saida) + ("\r\n" if saida else "")).encode("ascii"), sem_id
