# InscricaoWhatsapp

Sistema de inscrição de alunos em torneios de judô por WhatsApp. O repositório contém duas AWS Lambdas em Python:

- **Webhook**: recebe a verificação e as mensagens da API da Meta (WhatsApp), valida a assinatura opcionalmente e publica cada mensagem em uma fila SQS FIFO.
- **Processamento**: consome a fila SQS, usa a OpenAI para transformar texto informal em dados estruturados e mantém um fluxo de confirmação antes de alterar as inscrições no DynamoDB.

## Arquitetura

```text
WhatsApp / Meta
      |
      | GET (verificação) ou POST (mensagem)
      v
whatsapp-webhook/lambda_function.py
      |
      | SQS FIFO
      v
whatsapp-processamento/lambda_function.py
      |
      +-- extracao.py       Extrai intenção e dados dos alunos com a API da OpenAI
      +-- conversa.py       Conduz o fluxo e os estados da conversa
      +-- busca.py          Faz busca aproximada de alunos e torneios
      +-- repositorio.py    Salva estado e dados no DynamoDB
```

O fluxo de texto livre pode identificar inscrições, consultas e remoções. Quando encontra nomes ambíguos ou dados de cadastro incompletos, a Lambda pede esclarecimentos e só grava depois de uma confirmação explícita do usuário.

## Organização

```text
whatsapp-webhook/
  lambda_function.py       Handler do webhook da Meta e publicação no SQS

whatsapp-processamento/
  lambda_function.py       Handler SQS e coordenação do processamento
  extracao.py              Chamada à OpenAI com saída JSON Schema
  conversa.py              Máquina de estados e respostas ao professor
  busca.py                 Normalização e correspondência aproximada de nomes
  repositorio.py           Operações DynamoDB e deduplicação de mensagens

README.md                  Documentação do projeto
.gitignore                 Exclusões locais
```

## Pré-requisitos

- Conta AWS com permissões para criar e acessar Lambdas, SQS, API Gateway e DynamoDB.
- Aplicativo da Meta configurado para a WhatsApp Cloud API.
- API key da OpenAI.
- Python 3 (com o SDK `boto3` disponível no ambiente Lambda).

Não há um `requirements.txt`, infraestrutura como código ou scripts de implantação neste repositório. As funções dependem do SDK AWS fornecido pelo runtime Lambda; pacotes externos além de `boto3` não são usados diretamente.

## Configuração AWS

### Variáveis da Lambda de webhook

| Variável | Descrição |
|---|---|
| `VERIFY_TOKEN` | Token usado pela Meta na verificação do webhook. |
| `QUEUE_URL` | URL da fila SQS FIFO de mensagens. |
| `APP_SECRET` | Opcional. Se informado, valida `X-Hub-Signature-256` com HMAC SHA-256. |

A configuração da fila de entrada deve usar uma SQS FIFO. A Lambda envia `MessageGroupId=whatsapp` e usa o ID da mensagem como `MessageDeduplicationId`.

### Variáveis da Lambda de processamento

| Variável | Padrão | Descrição |
|---|---|---|
| `OPENAI_API_KEY` | — | API key usada pela função de extração. |
| `ALUNOS_TABELA` | `alunos` | Tabela DynamoDB de alunos. |
| `CONVERSA_TABELA` | `conversa` | Tabela DynamoDB do estado das conversas. |
| `TORNEIOS_TABELA` | `torneios` | Tabela DynamoDB dos torneios. |
| `INSCRICOES_TABELA` | `inscricoes` | Tabela DynamoDB das inscrições confirmadas. |
| `MENSAGENS_TABELA` | `mensagens_processadas` | Tabela DynamoDB usada para deduplicar mensagens. |
| `CONTEXTO_EXPIRA_HORAS` | `4` | Tempo antes que o estado conversacional expire. |

A chave da tabela de conversas é `telefone`; o estado é armazenado como JSON. A tabela de mensagens processadas usa `message_id` como chave e um campo `expira_em` TTL de sete dias.

## Implantação manual

O conteúdo de cada diretório pode ser enviado como pacote ou carregado diretamente no console da AWS. Configure o handler como:

```text
whatsapp-webhook:        lambda_function.lambda_handler
whatsapp-processamento:  lambda_function.lambda_handler
```

Configure o SQS FIFO como gatilho da Lambda de processamento. Configure também um API Gateway HTTP ou REST como gatilho da Lambda de webhook e registre essa URL no painel da WhatsApp Cloud API.

As funções foram escritas para expor o diretório de origem no `PYTHONPATH` da Lambda. Em ambientes fora da AWS, execute os módulos a partir de `whatsapp-processamento/`.

## Uso do chatbot

Exemplos de mensagens aceitas:

```text
Pedro Santos, Maria Eduarda
Inscrever João da Silva no Paulista por Faixas
O Pedro está inscrito no Copa ABC Kids?
Remove Maria Eduarda do Paulista por Faixas
Cancelar
```

A IA chama o modelo `gpt-4o-mini` e solicita saída JSON estrita. Somente os dados efetivamente escritos na mensagem são extraídos; nomes desconhecidos são oferecidos para cadastro e o fluxo exige confirmações antes de escrever no DynamoDB.

## Detalhes importantes

- Mensagens de mídia são aceitas pelo webhook, mas a Lambda de processamento ainda ignora conteúdo sem texto.
- Os textos das respostas são registrados nos logs; o envio automático das respostas pelo WhatsApp ainda não está implementado neste repositório.
- Retries da SQS voltam a liberar o ID da mensagem após exceções, permitindo reprocessamento.
- Não há testes ou scripts locais versionados atualmente.
