"""Acesso ao DynamoDB. Por enquanto só leitura da tabela de alunos."""
import json
import os
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from busca import normalizar

# Mesma constante do importar_alunos.py: garante o mesmo aluno_id para o mesmo aluno.
NAMESPACE_ALUNOS = uuid.UUID("6f1d2c1e-8a3b-4c57-9d0e-2b7a5c4e1f90")

CACHE_SEGUNDOS = 300
_CACHE = {"quando": 0.0, "alunos": None}
TTL_MENSAGENS_SEGUNDOS = 7 * 24 * 3600  # registros de deduplicação expiram em 7 dias


def carregar_alunos() -> list:
    """Lê a tabela inteira (com cache em memória) para a busca aproximada."""
    agora = time.time()
    if _CACHE["alunos"] is not None and agora - _CACHE["quando"] < CACHE_SEGUNDOS:
        return _CACHE["alunos"]
    import boto3  # já vem no ambiente Python do Lambda

    tabela = boto3.resource("dynamodb").Table(os.environ.get("ALUNOS_TABELA", "alunos"))
    alunos, chave = [], None
    while True:
        resp = tabela.scan(ExclusiveStartKey=chave) if chave else tabela.scan()
        alunos.extend(resp.get("Items", []))
        chave = resp.get("LastEvaluatedKey")
        if not chave:
            break
    _CACHE["alunos"], _CACHE["quando"] = alunos, agora
    return alunos


def _tabela(nome_env: str, padrao: str):
    import boto3

    return boto3.resource("dynamodb").Table(os.environ.get(nome_env, padrao))


def registrar_mensagem(message_id: str) -> bool:
    """
    Marca a mensagem como em processamento.
    True  = primeira vez (pode processar).
    False = já registrada (duplicata; ignorar).
    """
    from botocore.exceptions import ClientError

    try:
        _tabela("MENSAGENS_TABELA", "mensagens_processadas").put_item(
            Item={"message_id": message_id, "expira_em": int(time.time()) + TTL_MENSAGENS_SEGUNDOS},
            ConditionExpression="attribute_not_exists(message_id)",
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def liberar_mensagem(message_id: str) -> None:
    """Remove o registro, para que uma nova tentativa (retry da SQS) não seja ignorada."""
    _tabela("MENSAGENS_TABELA", "mensagens_processadas").delete_item(Key={"message_id": message_id})


def montar_aluno(nome: str, dados: dict) -> dict:
    """Monta o item de aluno novo (nome + dados já validados: data_nascimento e sexo)."""
    nome = nome.strip()
    nome_norm = normalizar(nome)
    item = {
        "aluno_id": str(uuid.uuid5(NAMESPACE_ALUNOS, f"{nome_norm}|{dados['data_nascimento']}")),
        "nome": nome,
        "nome_normalizado": nome_norm,
        "data_nascimento": dados["data_nascimento"],
        "sexo": dados["sexo"],
    }
    for campo in ("academia", "faixa"):
        if dados.get(campo):
            item[campo] = str(dados[campo]).strip()
    if dados.get("peso_kg") is not None:
        item["peso_kg"] = Decimal(str(dados["peso_kg"]))
    return item


class Repositorio:
    """Acesso ao DynamoDB usado pela conversa (as tabelas foram criadas pelo criar_tabelas.sh)."""

    def carregar_estado(self, telefone: str):
        item = _tabela("CONVERSA_TABELA", "conversa").get_item(Key={"telefone": telefone}).get("Item")
        return json.loads(item["estado_json"]) if item else None

    def salvar_estado(self, telefone: str, estado: dict) -> None:
        _tabela("CONVERSA_TABELA", "conversa").put_item(Item={
            "telefone": telefone,
            "estado_json": json.dumps(estado, ensure_ascii=False),
            "atualizado_em": int(estado["atualizado_em"]),
        })

    def carregar_alunos(self) -> list:
        return carregar_alunos()

    def criar_aluno(self, aluno: dict) -> None:
        _tabela("ALUNOS_TABELA", "alunos").put_item(Item=aluno)
        _CACHE["alunos"] = None  # força recarregar a lista na próxima busca

    def torneios_abertos(self) -> list:
        tabela = _tabela("TORNEIOS_TABELA", "torneios")
        itens, chave = [], None
        while True:
            resp = tabela.scan(ExclusiveStartKey=chave) if chave else tabela.scan()
            itens.extend(resp.get("Items", []))
            chave = resp.get("LastEvaluatedKey")
            if not chave:
                break
        return [t for t in itens if t.get("status") == "aberto"]

    def inscritos(self, torneio_id: str) -> list:
        from boto3.dynamodb.conditions import Key

        tabela = _tabela("INSCRICOES_TABELA", "inscricoes")
        ids, chave = [], None
        while True:
            args = {"KeyConditionExpression": Key("torneio_id").eq(torneio_id)}
            if chave:
                args["ExclusiveStartKey"] = chave
            resp = tabela.query(**args)
            ids.extend(i["aluno_id"] for i in resp.get("Items", []))
            chave = resp.get("LastEvaluatedKey")
            if not chave:
                break
        return ids

    def inscrever(self, torneio_id: str, aluno_id: str, peso_kg=None) -> None:
        item = {
            "torneio_id": torneio_id,
            "aluno_id": aluno_id,
            "status": "confirmada",
            "criado_em": datetime.now(timezone.utc).isoformat(),
        }
        if peso_kg is not None:
            item["peso_kg"] = Decimal(str(peso_kg))
        _tabela("INSCRICOES_TABELA", "inscricoes").put_item(Item=item)

    def remover_inscricao(self, torneio_id: str, aluno_id: str) -> None:
        _tabela("INSCRICOES_TABELA", "inscricoes").delete_item(
            Key={"torneio_id": torneio_id, "aluno_id": aluno_id})
