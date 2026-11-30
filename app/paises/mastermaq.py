"""Arquivo PONTO.TXT para o MasterFolha / NG Folha da Mastermaq (Outros -> Importação, leiaute Modelo 1).

Leiaute "Layout de arquivos que permitirão a integração com o sistema MasterFolha" (área de parceiros da Mastermaq,
Leiaute Ponto), Modelo 1, 31 posições por linha, uma linha por evento de cada funcionário:
  1-6 código do funcionário | 7-8 filial (00 = matriz) | 9-11 código do evento
  12-18 referência (quantidade, 9999.99) | 19-31 valor (9999999999.99; zeros quando vai a referência)
Exemplo do próprio leiaute: 000004000900002.000000000000.00

A referência é a quantidade: horas extras, horas de atraso, horas noturnas e dias de falta. Por isso faltas e DSR
descontado vão em dias e o resto em horas; as horas podem ir em decimais (1h30 = 1.50) ou em horas e minutos
(1h30 = 1.30), conforme o evento esteja cadastrado no MasterFolha. O valor vai sempre zerado: quem calcula é a folha.

O MasterFolha acha o funcionário só pelo código dele: vai no campo Matrícula da ficha. Quem não tem código fica de
fora e é avisado. Este módulo não aparece nas telas por si: os textos ficam em fase2.py e nos templates."""
import json
import re

# chave -> (campo da linha do fechamento, nome para a tela, "dia" ou "hora")
EVENTOS = {
    "extra_normal": ("extra_normal", "Horas extras em dia normal", "hora"),
    "extra_especial": ("extra_especial", "Horas extras em folga ou feriado", "hora"),
    "noturno": ("noturno", "Adicional noturno (horas)", "hora"),
    "falta": ("faltas", "Faltas (dias)", "dia"),
    "dsr": ("dsr_perdidos", "DSR descontado (dias)", "dia"),
    "atraso": ("debito", "Atrasos e saídas antecipadas", "hora"),
    "dsr_extras": ("dsr_extras", "DSR sobre horas extras", "hora"),
    "intervalo": ("intervalo_suprimido", "Intervalo não concedido (art. 71)", "hora"),
}
UNIDADES = ("decimal", "hhmm")
NOME_ARQUIVO = "PONTO.TXT"


def config(e) -> dict:
    try:
        c = json.loads(e.mastermaq or "{}")
    except (ValueError, TypeError):
        c = {}
    ev = c.get("eventos") or {}
    return {"filial": str(c.get("filial") or "00").zfill(2)[-2:],
            "unidade": c.get("unidade") if c.get("unidade") in UNIDADES else "decimal",
            "eventos": {k: str(ev.get(k) or "") for k in EVENTOS}}


def configurado(e) -> bool:
    return any(config(e)["eventos"].values())


def limpar(filial: str, unidade: str, eventos: dict) -> tuple[dict | None, str]:
    """Confere o que o gestor digitou. Devolve (config, erro)."""
    so = lambda v, n: re.sub(r"\D", "", str(v or ""))[:n]   # noqa: E731
    fil = so(filial, 2)
    if (filial or "").strip() and not fil:
        return None, "Filial no MasterFolha: só números (00 para a matriz)."
    evs = {k: so(eventos.get(k), 3).lstrip("0") for k in EVENTOS}
    usados = [v for v in evs.values() if v]
    if len(usados) != len(set(usados)):
        return None, "Dois itens estão com o mesmo código de evento."
    return {"filial": (fil or "0").zfill(2), "unidade": unidade if unidade in UNIDADES else "decimal",
            "eventos": evs}, ""


def _ref(qtd: int, tipo: str, unidade: str) -> str:
    """Referência em 7 posições, 9999.99: 3 dias -> 0003.00; 90 min -> 0001.50 (decimal) ou 0001.30 (hh.mm)."""
    qtd = max(0, int(qtd))
    if tipo == "dia":
        cent = qtd * 100
    elif unidade == "decimal":
        cent = round(qtd * 100 / 60)
    else:
        cent = (qtd // 60) * 100 + qtd % 60
    cent = min(cent, 999999)
    return f"{cent // 100:04d}.{cent % 100:02d}"


def codigo_funcionario(rh) -> str:
    m = re.sub(r"\D", "", (rh.matricula if rh else "") or "").lstrip("0")
    return m if m and len(m) <= 6 else ""


def gerar(e, f, linhas_rh: list[tuple]) -> tuple[bytes, list[str]]:
    """linhas_rh: [(linha do fechamento, DadosRH ou None)]. Devolve (arquivo, nomes sem código)."""
    c = config(e)
    saida, sem_id = [], []
    for ln, rh in linhas_rh:
        cod = codigo_funcionario(rh)
        itens = [(c["eventos"][k], int(getattr(ln, campo) or 0), tipo)
                 for k, (campo, _, tipo) in EVENTOS.items()]
        itens = [i for i in itens if i[0] and i[1] > 0]
        if not cod:
            if itens:
                sem_id.append(ln.usuario.nome)
            continue
        for evento, qtd, tipo in itens:
            reg = cod.zfill(6) + c["filial"] + evento.zfill(3) + _ref(qtd, tipo, c["unidade"]) + "0000000000.00"
            assert len(reg) == 31, len(reg)
            saida.append(reg)
    return ("\r\n".join(saida) + ("\r\n" if saida else "")).encode("ascii"), sem_id
