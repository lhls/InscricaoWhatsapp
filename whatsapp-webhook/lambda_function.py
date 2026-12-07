import base64
import hashlib
import hmac
import json
import os

import boto3

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "")
QUEUE_URL = os.environ.get("QUEUE_URL", "")
# Opcional: segredo do app da Meta. Se estiver definido, a assinatura de cada
# POST é validada (só a Meta consegue gerar uma assinatura válida).
APP_SECRET = os.environ.get("APP_SECRET", "")

sqs = boto3.client("sqs")


def corpo_bruto(event) -> bytes:
    corpo = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(corpo)
    return corpo.encode("utf-8")


def assinatura_valida(event, bruto: bytes) -> bool:
    if not APP_SECRET:
        return True  # validação desativada
    cabecalhos = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    recebida = cabecalhos.get("x-hub-signature-256", "")
    esperada = "sha256=" + hmac.new(APP_SECRET.encode("utf-8"), bruto, hashlib.sha256).hexdigest()
    return hmac.compare_digest(recebida, esperada)


def montar_payload(msg: dict) -> dict:
    tipo = msg.get("type")
    midia = msg.get(tipo, {}) if tipo in ("image", "audio", "document", "video") else {}
    return {
        "message_id": msg.get("id"),
        "from": msg.get("from"),
        "timestamp": msg.get("timestamp"),
        "tipo": tipo,
        "mensagem": msg.get("text", {}).get("body") if tipo == "text" else None,
        "midia_id": midia.get("id"),
        "legenda": midia.get("caption"),
    }


def lambda_handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method", "")

    # Verificação do webhook (GET), exigida pela Meta ao cadastrar a URL
    if method == "GET":
        params = event.get("queryStringParameters") or {}
        if params.get("hub.mode") == "subscribe" and params.get("hub.verify_token") == VERIFY_TOKEN:
            return {"statusCode": 200, "body": params.get("hub.challenge")}
        return {"statusCode": 403, "body": "Token inválido"}

    # Recebimento de mensagens (POST)
    if method == "POST":
        bruto = corpo_bruto(event)
        if not assinatura_valida(event, bruto):
            print("Assinatura inválida; requisição descartada.")
            return {"statusCode": 403, "body": "Assinatura inválida"}

        body = json.loads(bruto or b"{}")
        for entry in body.get("entry", []):
            for change in entry.get("changes", []):
                # Notificações de status (entregue/lido) vêm em "statuses", não em "messages"
                for msg in change.get("value", {}).get("messages", []):
                    payload = montar_payload(msg)
                    sqs.send_message(
                        QueueUrl=QUEUE_URL,
                        MessageBody=json.dumps(payload),
                        MessageGroupId="whatsapp",            # obrigatório em fila FIFO
                        MessageDeduplicationId=msg.get("id"),  # evita duplicatas (janela de 5 min)
                    )
                    print(f"Enviado para SQS: tipo={payload['tipo']} id={payload['message_id']}")

        return {"statusCode": 200, "body": "OK"}

    return {"statusCode": 405, "body": "Método não permitido"}
