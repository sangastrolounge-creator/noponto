"""Arquivo de lançamentos para o Domínio Folha (Thomson Reuters): Utilitários -> Importação -> de Arquivo Texto ->
de Lançamentos.

Leiaute "Importação Arquivo Texto | De Lançamentos" da Central de Soluções da Domínio (solução 8813), registro 10,
48 posições por linha, uma linha por rubrica de cada funcionário:
  1-2 fixo "10" | 3-12 código do empregado | 13-18 competência (AAAAMM) | 19-27 código da rubrica
  28-29 tipo do processo (11 mensal, 41 adiantamento, 42 complementar...) | 30-38 valor | 39-48 código da empresa

O valor vai com 2 decimais implícitos. Na importação a Domínio pergunta se as horas estão em horas decimais ou em
horas e minutos (o mesmo do campo Lançamento de horas, em Controle -> Parâmetros -> Geral -> Cálculo): o gestor
escolhe igual aqui. 1h30 vira 000000150 (decimal) ou 000000130 (horas e minutos).

A Domínio acha o funcionário só pelo código do empregado: ele vai no campo Matrícula da ficha. Quem não tem código
fica de fora do arquivo e é avisado. Os códigos das rubricas são de cada escritório: o gestor cadastra com o
contador em Configurações -> Contador. Este módulo não aparece nas telas por si: os textos ficam em fase2.py e nos
templates. Os itens são os mesmos do Alterdata (paises/alterdata.py)."""
import json
import re

from .alterdata import EVENTOS

UNIDADES = ("decimal", "hhmm")
PROCESSOS = ("11", "41", "42")


def config(e) -> dict:
    try:
        c = json.loads(e.dominio or "{}")
    except (ValueError, TypeError):
        c = {}
    ev = c.get("eventos") or {}
    return {"empresa": str(c.get("empresa") or ""),
            "unidade": c.get("unidade") if c.get("unidade") in UNIDADES else "decimal",
            "processo": c.get("processo") if c.get("processo") in PROCESSOS else "11",
            "eventos": {k: str(ev.get(k) or "") for k in EVENTOS}}


def configurado(e) -> bool:
    c = config(e)
    return bool(c["empresa"]) and any(c["eventos"].values())


def limpar(empresa: str, unidade: str, processo: str, eventos: dict) -> tuple[dict | None, str]:
    """Confere o que o gestor digitou. Devolve (config, erro)."""
    so = lambda v, n: re.sub(r"\D", "", str(v or ""))[:n]   # noqa: E731
    emp = so(empresa, 10).lstrip("0")
    evs = {k: so(eventos.get(k), 9).lstrip("0") for k in EVENTOS}
    if (empresa or "").strip() and not emp:
        return None, "Código da empresa na Domínio: só números."
    usados = [v for v in evs.values() if v]
    if len(usados) != len(set(usados)):
        return None, "Dois itens estão com a mesma rubrica."
    return {"empresa": emp, "unidade": unidade if unidade in UNIDADES else "decimal",
            "processo": processo if processo in PROCESSOS else "11", "eventos": evs}, ""


def _num(v, n: int) -> str:
    d = re.sub(r"\D", "", str(v or ""))
    return (d or "0")[-n:].rjust(n, "0")


def _valor(minutos: int, unidade: str) -> str:
    """9 posições com 2 decimais implícitos: 90 min -> 150 (1,50 h) ou 130 (1h30)."""
    minutos = max(0, int(minutos))
    v = round(minutos * 100 / 60) if unidade == "decimal" else (minutos // 60) * 100 + minutos % 60
    return str(v).rjust(9, "0")[-9:]


def codigo_empregado(rh) -> str:
    m = re.sub(r"\D", "", (rh.matricula if rh else "") or "").lstrip("0")
    return m if m and len(m) <= 10 else ""


def nome_arquivo(f) -> str:
    return f"dominio-lancamentos-{f.fim:%Y%m}.txt"


def gerar(e, f, linhas_rh: list[tuple]) -> tuple[bytes, list[str]]:
    """linhas_rh: [(linha do fechamento, DadosRH ou None)]. Devolve (arquivo, nomes sem código)."""
    c = config(e)
    comp = f.fim.strftime("%Y%m")
    saida, sem_id = [], []
    for ln, rh in linhas_rh:
        cod = codigo_empregado(rh)
        tem = any(c["eventos"][k] and int(getattr(ln, campo) or 0) > 0 for k, (campo, _) in EVENTOS.items())
        if not cod:
            if tem:
                sem_id.append(ln.usuario.nome)
            continue
        for chave, (campo, _) in EVENTOS.items():
            rubrica = c["eventos"][chave]
            minutos = int(getattr(ln, campo) or 0)
            if not rubrica or minutos <= 0:
                continue
            reg = ("10" + _num(cod, 10) + comp + _num(rubrica, 9) + c["processo"]
                   + _valor(minutos, c["unidade"]) + _num(c["empresa"], 10))
            assert len(reg) == 48, len(reg)
            saida.append(reg)
    return ("\r\n".join(saida) + ("\r\n" if saida else "")).encode("ascii"), sem_id
