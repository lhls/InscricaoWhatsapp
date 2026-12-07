"""Lambda processador: lê a fila e conduz a conversa com o professor."""
import json

from conversa import tratar_mensagem
from extracao import extrair
from repositorio import Repositorio, liberar_mensagem, registrar_mensagem


def extrair_com_log(texto: str) -> dict:
    resultado = extrair(texto)
    print("Extração:", json.dumps(resultado, ensure_ascii=False))
    return resultado


def lambda_handler(event, context):
    for record in event["Records"]:
        body = json.loads(record["body"])
        message_id = body.get("message_id")  # ausente em eventos de teste antigos
        mensagem = body.get("mensagem")
        telefone = body.get("from") or "teste"
        print(f"Processando: id={message_id} tipo={body.get('tipo', 'text')} texto={mensagem!r}")

        if message_id and not registrar_mensagem(message_id):
            print(f"Mensagem {message_id} já processada; ignorando.")
            continue

        try:
            if not mensagem:
                print("Mensagem sem texto (imagem, áudio etc.); ignorada por enquanto.")
                continue
            respostas = tratar_mensagem(telefone, mensagem, Repositorio(), extrair_com_log)
            for resposta in respostas:
                print("RESPOSTA AO USUÁRIO:\n" + resposta)  # o envio pelo WhatsApp vem depois
        except Exception:
            if message_id:
                liberar_mensagem(message_id)  # permite que o retry da SQS reprocesse
            raise

    return {"statusCode": 200}
