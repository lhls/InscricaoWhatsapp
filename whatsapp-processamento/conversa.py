"""
Conversa com o professor: estado e fluxo de confirmação (máquina de estados).

Este módulo não conhece AWS nem OpenAI. Recebe o acesso aos dados ("repo") e a
função de extração ("extrair") como parâmetros, o que permite testar tudo
localmente (veja testes_conversa.py).

Fases do estado ("fase"):
  livre               nada em andamento
  resolvendo          perguntou qual de vários alunos parecidos é o certo
  cadastro_oferta     aluno não encontrado; perguntou se cadastra como novo
  cadastro_dados      aguardando nascimento e sexo do aluno novo
  cadastro_confirma   aguardando "ok" para gravar o aluno novo
  escolhendo_torneio  aguardando a escolha do torneio
  confirmando         aguardando "ok" para gravar o lote
"""
import os
import re
import time

from busca import buscar_candidatos, buscar_torneios, decidir, normalizar
from repositorio import montar_aluno

SIM = {"ok", "sim", "s", "confirmo", "confirma", "confirmar", "pode", "pode ser",
       "isso", "isso mesmo", "beleza", "blz", "certo", "claro", "positivo", "yes"}
NAO = {"nao", "n", "negativo", "errado"}
NENHUM = {"nenhum", "nenhuma", "nenhum deles", "nenhuma delas"}
CANCELAR = {"cancela", "cancelar", "cancelado", "cancela tudo", "cancelar tudo",
            "descarta", "descartar", "esquece", "esquecer"}


# ----------------------------------------------------------------------
# Estado
# ----------------------------------------------------------------------
def novo_estado() -> dict:
    return {
        "fase": "livre",
        "operacao": None,        # "inscrever" ou "remover"
        "torneio": None,         # {"torneio_id", "nome"}: torneio ativo
        "lote": [],              # alunos já resolvidos
        "pendencias": [],        # alunos que ainda precisam de resposta
        "cadastro": None,        # aluno novo em andamento
        "opcoes_torneio": [],
        "atualizado_em": 0,
    }


def contexto_expirado(estado: dict, agora: float) -> bool:
    horas = float(os.environ.get("CONTEXTO_EXPIRA_HORAS", "4"))
    return agora - estado.get("atualizado_em", 0) > horas * 3600


def _fluxo_aberto(e: dict) -> bool:
    return bool(e["lote"] or e["pendencias"] or e["fase"] != "livre")


def _limpar_fluxo(e: dict) -> None:
    """Descarta o fluxo em andamento. O torneio ativo é mantido."""
    e.update({"fase": "livre", "operacao": None, "lote": [], "pendencias": [],
              "cadastro": None, "opcoes_torneio": []})


# ----------------------------------------------------------------------
# Textos
# ----------------------------------------------------------------------
def _resp(texto: str) -> str:
    """Resposta curta normalizada: sem acento, sem pontuação, minúscula."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", normalizar(texto))).strip()


def _data_br(iso) -> str:
    if not iso:
        return "?"
    ano, mes, dia = iso.split("-")
    return f"{dia}/{mes}/{ano}"


def _descrever(a: dict) -> str:
    detalhes = []
    if a.get("data_nascimento"):
        detalhes.append("nasc. " + _data_br(a["data_nascimento"]))
    if a.get("academia"):
        detalhes.append(a["academia"])
    return a["nome"] + (f" ({', '.join(detalhes)})" if detalhes else "")


def _normalizar_sexo(valor):
    return {"m": "M", "masculino": "M", "f": "F", "feminino": "F"}.get(normalizar(str(valor or "")))


def _resumo_dados(d: dict) -> str:
    partes = [f"nasc. {_data_br(d['data_nascimento'])}", f"sexo {d['sexo']}"]
    if d.get("academia"):
        partes.append(f"academia {d['academia']}")
    if d.get("faixa"):
        partes.append(f"faixa {d['faixa']}")
    if d.get("peso_kg") is not None:
        partes.append(f"{d['peso_kg']} kg")
    return ", ".join(partes)


def _lista_torneios(opcoes: list) -> str:
    return "\n".join(f"{i}) {t['nome']}" + (f" - {_data_br(t['data_evento'])}" if t.get("data_evento") else "")
                     for i, t in enumerate(opcoes, start=1))


def _msg_incerto(p: dict) -> str:
    linhas = [f"Achei mais de um aluno parecido com '{p['item']['nome']}':"]
    linhas += [f"{i}) {_descrever(c)}" for i, c in enumerate(p["candidatos"], start=1)]
    linhas.append("Responda com o número, ou 'nenhum' se não for nenhum deles.")
    return "\n".join(linhas)


def _simples(t: dict) -> dict:
    return {"torneio_id": t["torneio_id"], "nome": t["nome"], "data_evento": t.get("data_evento")}


# ----------------------------------------------------------------------
# Ponto de entrada
# ----------------------------------------------------------------------
def tratar_mensagem(telefone: str, texto: str, repo, extrair, agora: float = None) -> list:
    """Processa uma mensagem do professor e devolve as respostas (lista de textos)."""
    agora = agora if agora is not None else time.time()
    estado = repo.carregar_estado(telefone)
    if not estado or contexto_expirado(estado, agora):
        estado = novo_estado()
    respostas = _despachar(estado, texto, repo, extrair)
    estado["atualizado_em"] = agora
    repo.salvar_estado(telefone, estado)
    return respostas


def _despachar(e: dict, texto: str, repo, extrair) -> list:
    n = _resp(texto)

    if n in CANCELAR:
        if _fluxo_aberto(e):
            _limpar_fluxo(e)
            return ["Fluxo cancelado. Nada foi gravado."]
        return ["Não há nenhum fluxo em andamento."]

    tratadores = {
        "resolvendo": lambda: _tratar_resolvendo(e, n, repo),
        "cadastro_oferta": lambda: _tratar_cadastro_oferta(e, n, repo),
        "cadastro_dados": lambda: _tratar_cadastro_dados(e, texto, n, repo, extrair),
        "cadastro_confirma": lambda: _tratar_cadastro_confirma(e, texto, n, repo, extrair),
        "escolhendo_torneio": lambda: _tratar_escolhendo_torneio(e, texto, n, repo),
        "confirmando": lambda: _tratar_confirmando(e, n, repo),
    }
    if e["fase"] in tratadores:
        resposta = tratadores[e["fase"]]()
        if resposta is not None:
            return resposta
    return _tratar_texto_livre(e, texto, repo, extrair)


# ----------------------------------------------------------------------
# Respostas curtas por fase (regras no código; a IA só entra em texto livre)
# ----------------------------------------------------------------------
def _tratar_resolvendo(e, n, repo):
    p = e["pendencias"][0]
    if n.isdigit() and 1 <= int(n) <= len(p["candidatos"]):
        _adicionar_lote(e, p["candidatos"][int(n) - 1], p["item"])
        e["pendencias"].pop(0)
        return _avancar(e, repo)
    if n in NAO or n in NENHUM:
        if e["operacao"] == "remover":
            e["pendencias"].pop(0)
            return [f"Ok, ignorei '{p['item']['nome']}'."] + _avancar(e, repo)
        p["decisao"], p["candidatos"] = "nao_encontrado", []
        return _avancar(e, repo)
    return None


def _tratar_cadastro_oferta(e, n, repo):
    p = e["pendencias"][0]
    if n in SIM:
        e["fase"], e["cadastro"] = "cadastro_dados", {"dados": {}}
        return [f"Me envie a data de nascimento e o sexo de {p['item']['nome']} "
                "(ex.: 12/05/2013 masculino). Pode incluir academia, faixa e peso."]
    if n in NAO:
        e["pendencias"].pop(0)
        return [f"Ok, deixei '{p['item']['nome']}' de fora."] + _avancar(e, repo)
    return None


def _tratar_cadastro_dados(e, texto, n, repo, extrair):
    p = e["pendencias"][0]
    nome = p["item"]["nome"]
    if n in NAO:
        e["pendencias"].pop(0)
        e["cadastro"] = None
        return [f"Ok, deixei '{nome}' de fora."] + _avancar(e, repo)

    dados = e["cadastro"]["dados"]
    res = extrair(f"{nome} {texto}")
    if res["itens"]:
        it = res["itens"][0]
        for campo in ("data_nascimento", "academia", "faixa", "peso_kg"):
            if it.get(campo) not in (None, ""):
                dados[campo] = it[campo]
        sexo = _normalizar_sexo(it.get("sexo"))
        if sexo:
            dados["sexo"] = sexo

    faltando = []
    if not dados.get("data_nascimento"):
        faltando.append("a data de nascimento (dia/mês/ano)")
    if not dados.get("sexo"):
        faltando.append("o sexo (masculino ou feminino)")
    if faltando:
        e["fase"] = "cadastro_dados"
        return ["Ainda falta " + " e ".join(faltando) + "."]
    e["fase"] = "cadastro_confirma"
    return [f"Cadastrar {nome}, {_resumo_dados(dados)}? (sim/não)"]


def _tratar_cadastro_confirma(e, texto, n, repo, extrair):
    if n in SIM:
        p = e["pendencias"].pop(0)
        dados = e["cadastro"]["dados"]
        aluno = montar_aluno(p["item"]["nome"], dados)
        repo.criar_aluno(aluno)
        e["cadastro"] = None
        _adicionar_lote(
            e,
            {"aluno_id": aluno["aluno_id"], "nome": aluno["nome"],
             "academia": aluno.get("academia"), "data_nascimento": aluno["data_nascimento"]},
            {"peso_kg": dados.get("peso_kg")},
        )
        return [f"Aluno {aluno['nome']} cadastrado."] + _avancar(e, repo)
    if n in NAO:
        e["cadastro"]["dados"] = {}
        e["fase"] = "cadastro_dados"
        return ["Ok, me mande os dados corretos (ou 'cancelar')."]
    return _tratar_cadastro_dados(e, texto, n, repo, extrair)  # texto = correção dos dados


def _tratar_escolhendo_torneio(e, texto, n, repo):
    opcoes = e["opcoes_torneio"]
    if n.isdigit() and 1 <= int(n) <= len(opcoes):
        e["torneio"] = opcoes[int(n) - 1]
        return _pedir_confirmacao(e, repo)
    decisao = decidir(buscar_torneios(texto, repo.torneios_abertos()))
    if decisao["decisao"] == "provavel":
        e["torneio"] = _simples(decisao["candidatos"][0])
        return _pedir_confirmacao(e, repo)
    return ["Não consegui identificar o torneio. Responda com o número:\n" + _lista_torneios(opcoes)]


def _tratar_confirmando(e, n, repo):
    if n in SIM:
        return _executar(e, repo)
    if n in NAO:
        return ["Ok. Diga o torneio correto, mande outros nomes, 'remove <nome>' "
                "ou responda 'cancelar' para descartar este lote."]
    return None


# ----------------------------------------------------------------------
# Texto livre: aqui a IA extrai os dados
# ----------------------------------------------------------------------
def _tratar_texto_livre(e, texto, repo, extrair):
    res = extrair(texto)
    itens, intencao = res["itens"], res["intencao"]
    notas = []

    if res.get("torneio"):
        decisao = decidir(buscar_torneios(res["torneio"], repo.torneios_abertos()))
        if decisao["decisao"] == "provavel":
            novo = _simples(decisao["candidatos"][0])
            atual = e["torneio"]
            if _fluxo_aberto(e) and atual and atual["torneio_id"] != novo["torneio_id"] and itens:
                return [f"Há um fluxo aberto para o torneio {atual['nome']}. "
                        "Termine ou cancele esse fluxo antes de começar outro torneio."]
            e["torneio"] = novo
            notas.append(f"Torneio ativo: {novo['nome']}.")
        else:
            e["torneio"] = None
            notas.append(f"Não consegui identificar o torneio '{res['torneio']}'. "
                         "Vou pedir para você escolher na confirmação.")

    if intencao == "consultar" and itens:
        return notas + _consultar(e, itens, repo)

    if intencao in ("inscrever", "remover") and itens:
        if e["operacao"] and e["operacao"] != intencao and _fluxo_aberto(e):
            return [f"Termine ou cancele o fluxo atual ({e['operacao']}) antes de começar outro ({intencao})."]
        if intencao == "remover" and not e["torneio"]:
            return notas + ["Diga de qual torneio remover (ex.: 'remove o Pedro do Copa ABC Kids')."]
        e["operacao"] = intencao
        notas += _incorporar_itens(e, itens, repo)
        return notas + _avancar(e, repo)

    if _fluxo_aberto(e):
        return notas + _avancar(e, repo)  # repete a pergunta pendente
    if notas:
        return notas
    return ["Não entendi. Mande os nomes dos alunos para inscrever "
            "(ex.: 'Pedro Santos, Maria Eduarda') ou 'remove <nome>'."]


def _incorporar_itens(e, itens, repo) -> list:
    alunos = repo.carregar_alunos()
    if e["operacao"] == "remover":
        inscritos = set(repo.inscritos(e["torneio"]["torneio_id"]))
        alunos = [a for a in alunos if a["aluno_id"] in inscritos]

    notas = []
    for item in itens:
        decisao = decidir(buscar_candidatos(item, alunos))
        if decisao["decisao"] == "provavel":
            _adicionar_lote(e, decisao["candidatos"][0], item)
        elif decisao["decisao"] == "incerto":
            e["pendencias"].append({"item": item, "decisao": "incerto", "candidatos": decisao["candidatos"]})
        elif e["operacao"] == "inscrever":
            e["pendencias"].append({"item": item, "decisao": "nao_encontrado", "candidatos": []})
        else:
            notas.append(f"Não encontrei '{item['nome']}' entre os inscritos de {e['torneio']['nome']}.")
    return notas


def _adicionar_lote(e, candidato: dict, item: dict) -> None:
    if any(a["aluno_id"] == candidato["aluno_id"] for a in e["lote"]):
        return
    e["lote"].append({
        "aluno_id": candidato["aluno_id"],
        "nome": candidato["nome"],
        "academia": candidato.get("academia"),
        "data_nascimento": candidato.get("data_nascimento"),
        "peso_kg": item.get("peso_kg"),
    })


def _consultar(e, itens, repo) -> list:
    if not e["torneio"]:
        return ["Diga de qual torneio quer consultar (ex.: 'o Pedro está no Copa ABC Kids?')."]
    torneio = e["torneio"]
    alunos = repo.carregar_alunos()
    inscritos = set(repo.inscritos(torneio["torneio_id"]))
    linhas = []
    for item in itens:
        na_lista = decidir(buscar_candidatos(item, [a for a in alunos if a["aluno_id"] in inscritos]))
        if na_lista["decisao"] == "provavel":
            linhas.append(f"{na_lista['candidatos'][0]['nome']} está inscrito em {torneio['nome']}.")
            continue
        na_base = decidir(buscar_candidatos(item, alunos))
        if na_base["decisao"] == "provavel":
            linhas.append(f"{na_base['candidatos'][0]['nome']} está na base, mas não inscrito em {torneio['nome']}.")
        elif na_base["decisao"] == "incerto":
            nomes = "; ".join(_descrever(c) for c in na_base["candidatos"])
            linhas.append(f"Há mais de um aluno parecido com '{item['nome']}': {nomes}.")
        else:
            linhas.append(f"Não encontrei '{item['nome']}' na base de alunos.")
    return linhas


# ----------------------------------------------------------------------
# Próxima pergunta, confirmação e gravação
# ----------------------------------------------------------------------
def _avancar(e, repo) -> list:
    """Decide qual é a próxima pergunta com base no estado atual."""
    if e["pendencias"]:
        p = e["pendencias"][0]
        if p["decisao"] == "incerto":
            e["fase"] = "resolvendo"
            return [_msg_incerto(p)]
        e["fase"] = "cadastro_oferta"
        return [f"Não achei '{p['item']['nome']}' na base de alunos. Cadastrar como aluno novo? (sim/não)"]
    if not e["lote"]:
        _limpar_fluxo(e)
        return ["Não há nenhum aluno para confirmar."]
    return _pedir_confirmacao(e, repo)


def _pedir_confirmacao(e, repo) -> list:
    notas = []
    if e["torneio"] is None:
        abertos = sorted(repo.torneios_abertos(), key=lambda t: t.get("data_evento") or "")
        if not abertos:
            return ["Não há torneio aberto cadastrado. Cadastre um torneio antes de continuar."]
        if len(abertos) == 1:
            e["torneio"] = _simples(abertos[0])
            notas.append(f"Só há um torneio aberto; vou usar {e['torneio']['nome']}.")
        else:
            e["fase"] = "escolhendo_torneio"
            e["opcoes_torneio"] = [_simples(t) for t in abertos]
            return ["Em qual torneio? Responda com o número:\n" + _lista_torneios(e["opcoes_torneio"])]

    if e["operacao"] == "inscrever":
        ja = set(repo.inscritos(e["torneio"]["torneio_id"]))
        repetidos = [a["nome"] for a in e["lote"] if a["aluno_id"] in ja]
        if repetidos:
            e["lote"] = [a for a in e["lote"] if a["aluno_id"] not in ja]
            notas.append("Já inscritos neste torneio (não incluí de novo): " + ", ".join(repetidos) + ".")
        if not e["lote"]:
            _limpar_fluxo(e)
            return notas + ["Nada novo para inscrever."]

    inscrever = e["operacao"] == "inscrever"
    cabecalho = (f"{'Inscrever' if inscrever else 'Remover'} {len(e['lote'])} aluno(s) "
                 f"{'no' if inscrever else 'do'} torneio {e['torneio']['nome']}?")
    linhas = [f"{i}. {_descrever(a)}" for i, a in enumerate(e["lote"], start=1)]
    rodape = "Responda 'ok' para confirmar, 'cancelar' para descartar, ou diga outro torneio."
    e["fase"] = "confirmando"
    return notas + ["\n".join([cabecalho] + linhas + [rodape])]


def _executar(e, repo) -> list:
    torneio, operacao = e["torneio"], e["operacao"]
    nomes = []
    for a in e["lote"]:
        if operacao == "inscrever":
            repo.inscrever(torneio["torneio_id"], a["aluno_id"], a.get("peso_kg"))
        else:
            repo.remover_inscricao(torneio["torneio_id"], a["aluno_id"])
        nomes.append(a["nome"])
    _limpar_fluxo(e)
    verbo = "Inscritos no" if operacao == "inscrever" else "Removidos do"
    return [f"{verbo} torneio {torneio['nome']}: " + ", ".join(nomes) + ".",
            f"Continuo no torneio {torneio['nome']} até você trocar ou o contexto expirar."]
