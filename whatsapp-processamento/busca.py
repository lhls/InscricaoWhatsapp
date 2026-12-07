"""Busca aproximada de alunos. Código puro: não acessa AWS nem OpenAI."""
import re
import unicodedata
from datetime import date, datetime
from difflib import SequenceMatcher

# ----------------------------------------------------------------------
# Busca aproximada de alunos (código puro, sem AWS nem OpenAI)
# ----------------------------------------------------------------------
LIMITE_PROVAVEL = 0.90   # pontuação mínima para considerar "provável"
FOLGA_PROVAVEL = 0.10    # diferença mínima para o 2º colocado
LIMITE_CANDIDATO = 0.70  # abaixo disso o aluno nem é mostrado


def normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto or "")
    sem_acento = "".join(c for c in sem_acento if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", sem_acento).strip().lower()


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def similaridade_nome(consulta: str, candidato: str) -> float:
    """Compara nomes já normalizados: tolera erro de digitação e nome do meio ausente."""
    if consulta == candidato:
        return 1.0
    s_total = _sim(consulta, candidato)
    tokens_c, tokens_a = consulta.split(), candidato.split()
    if not tokens_c or not tokens_a:
        return s_total
    s_tokens = sum(max(_sim(t, u) for u in tokens_a) for t in tokens_c) / len(tokens_c)
    return 0.4 * s_total + 0.6 * s_tokens


def tokens_conferem(consulta: str, candidato: str, minimo: float = 0.85) -> bool:
    """True se cada palavra da consulta aparece (quase igual) no candidato."""
    tokens_c, tokens_a = consulta.split(), candidato.split()
    if not tokens_c or not tokens_a:
        return False
    media = sum(max(_sim(t, u) for u in tokens_a) for t in tokens_c) / len(tokens_c)
    return media >= minimo


def calcular_idade(nascimento_iso: str, hoje: date) -> int:
    nasc = datetime.strptime(nascimento_iso, "%Y-%m-%d").date()
    return hoje.year - nasc.year - ((hoje.month, hoje.day) < (nasc.month, nasc.day))


def buscar_candidatos(item: dict, alunos: list, hoje: date = None) -> list:
    hoje = hoje or date.today()
    consulta = normalizar(item.get("nome"))
    academia_q = normalizar(item.get("academia") or "")
    resultado = []
    for aluno in alunos:
        nome_aluno = aluno.get("nome_normalizado") or normalizar(aluno.get("nome"))
        base = similaridade_nome(consulta, nome_aluno)
        if base < 0.5:
            continue
        pontos, motivos = base, []

        if item.get("data_nascimento"):
            if item["data_nascimento"] == aluno.get("data_nascimento"):
                pontos += 0.25
                motivos.append("nascimento confere")
            else:
                pontos -= 0.30
                motivos.append("nascimento diferente")
        elif item.get("idade_anos") is not None and aluno.get("data_nascimento"):
            dif = abs(calcular_idade(aluno["data_nascimento"], hoje) - item["idade_anos"])
            if dif == 0:
                pontos += 0.10
                motivos.append("idade confere")
            elif dif >= 2:
                pontos -= 0.15
                motivos.append("idade diferente")

        if academia_q:
            if tokens_conferem(academia_q, normalizar(aluno.get("academia"))):
                pontos += 0.10
                motivos.append("academia confere")
            else:
                pontos -= 0.10
                motivos.append("academia diferente")

        resultado.append({
            "aluno_id": aluno.get("aluno_id"),
            "nome": aluno.get("nome"),
            "academia": aluno.get("academia"),
            "data_nascimento": aluno.get("data_nascimento"),
            "pontuacao": round(min(pontos, 1.0), 3),
            "_bruta": pontos,
            "_nome_exato": base == 1.0,
            "motivos": motivos,
        })
    resultado.sort(key=lambda c: c["_bruta"], reverse=True)
    return resultado


def decidir(candidatos: list) -> dict:
    """
    Decisões:
      provavel        -> um candidato claramente melhor; pedir só um "confirma?"
      incerto         -> mais de um candidato (ou só um com pontuação baixa); pedir escolha
      nao_encontrado  -> ninguém parecido na base
    """
    if not candidatos or candidatos[0]["_bruta"] < LIMITE_CANDIDATO:
        return {"decisao": "nao_encontrado", "candidatos": [], "alternativas": []}

    topo = candidatos[0]
    piso = max(LIMITE_CANDIDATO, topo["_bruta"] - 0.25)
    relevantes = [c for c in candidatos if c["_bruta"] >= piso]
    publico = lambda lista: [{k: v for k, v in c.items() if not k.startswith("_")} for c in lista]

    exatos = [c for c in relevantes if c["_nome_exato"] and c["_bruta"] >= LIMITE_PROVAVEL]
    segundo = relevantes[1]["_bruta"] if len(relevantes) > 1 else None

    if len(exatos) == 1 and exatos[0] is topo:
        provavel = True
    else:
        provavel = topo["_bruta"] >= LIMITE_PROVAVEL and (
            segundo is None or topo["_bruta"] - segundo >= FOLGA_PROVAVEL
        )

    if provavel:
        return {"decisao": "provavel", "candidatos": publico([topo]),
                "alternativas": publico(relevantes[1:3])}
    return {"decisao": "incerto", "candidatos": publico(relevantes[:3]), "alternativas": []}


# ----------------------------------------------------------------------
# Busca de torneios pelo nome citado (tolera abreviações e erros de digitação)
# ----------------------------------------------------------------------
_PALAVRAS_VAZIAS = {"de", "da", "do", "das", "dos", "o", "a", "os", "as", "e", "no", "na",
                    "pro", "pra", "para", "em", "um", "uma"}


def _palavras(texto: str) -> list:
    return [p for p in re.findall(r"[a-z0-9]+", normalizar(texto)) if p not in _PALAVRAS_VAZIAS]


def buscar_torneios(citado: str, torneios: list) -> list:
    """
    A pontuação mede quanto das palavras citadas aparece no nome do torneio
    ("Por Faixas" contém tudo o que há em "Campeonato Paulista de Judô por Faixas").
    Devolve no mesmo formato de buscar_candidatos, para reaproveitar decidir().
    """
    palavras_c = _palavras(citado)
    resultado = []
    for t in torneios:
        palavras_t = _palavras(t["nome"])
        if not palavras_c or not palavras_t:
            continue
        pontos = sum(max(_sim(a, b) for b in palavras_t) for a in palavras_c) / len(palavras_c)
        if pontos < 0.5:
            continue
        resultado.append({
            "torneio_id": t["torneio_id"],
            "nome": t["nome"],
            "data_evento": t.get("data_evento"),
            "pontuacao": round(pontos, 3),
            "_bruta": pontos,
            "_nome_exato": palavras_c == palavras_t,
            "_tamanho": len(palavras_t),
        })
    resultado.sort(key=lambda c: (-c["_bruta"], c["_tamanho"]))
    return resultado
