# Avalon API

API FastAPI para a sessão Avalon observada nos HARs. Faz login, autentica o WebSocket e expõe os comandos e eventos capturados. O código funciona sem acesso aos arquivos HAR.

## Instalação

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn avalon.main:app --host 127.0.0.1 --port 8000
```

O `.env` foi criado localmente a partir do login autorizado e contém `AVALON_IDENTIFIER`, `AVALON_PASSWORD` e os cookies de metadados observados. Ele é ignorado pelo Git. Para configurar outra instalação, copie `.env.example` para `.env` e preencha os valores. O cookie `ssid` não deve ser incluído em `AVALON_COOKIE_METADATA`: ele é obtido novamente no login. `AVALON_LOGIN_TOKEN` e `AVALON_TURNSTILE_TOKEN` são opcionais; se o provedor exigir verificação, é necessário fornecer os valores válidos pelos meios autorizados.

O serviço abre em `http://127.0.0.1:8000/docs`. Ele não tem autenticação própria: mantenha-o em localhost ou adicione autenticação antes de disponibilizá-lo a outros clientes. Qualquer cliente com acesso pode consultar a conta e enviar operações, inclusive pelo comando genérico.

## Sessão

1. `POST /session/connect`: envia usuário e senha a `/api/v2/login`, usa o SSID retornado no cookie e na mensagem `authenticate` do WebSocket.
2. `GET /health`: informa a conexão e o horário estimado do servidor em milissegundos quando um `timeSync` já tiver chegado.
3. `POST /session/disconnect`: encerra a conexão. Para reconectar, use `/session/connect` novamente. Configure `AVALON_AUTO_CONNECT=true` para conectar ao iniciar a API.

O login usa o `User-Agent`, `Content-Type`, `Accept`, `Accept-Encoding`, cookie de metadados e formato de rastreamento capturados. IDs de rastreamento são gerados novamente. O socket usa `okhttp/4.12.0`, os metadados e o SSID novo; o cabeçalho de upgrade e a chave WebSocket são gerados pela biblioteca. Não são reutilizados SSID, cookies de sessão ou IDs de rastreamento antigos. Os cabeçalhos `Host` e `Content-Length` são calculados pela biblioteca HTTP.

## Consultas

- `GET /profile`, `GET /balances`, `GET /assets` e `GET /assets/top?instrument_type=blitz-option&region_id=8`.
- `GET /assets/{active_id}/mood`, `GET /trading-params?instrument_type=digital-option`, `GET /digital/assets` e `GET /digital/instruments/{asset_id}`.
- `GET /candles/first/{active_id}` e `POST /candles` para histórico. Por exemplo:

```json
{"active_id":84,"size":5,"to":1795784832,"count":100}
```

`size` é a escala da vela em segundos. `to` é timestamp Unix em segundos; também é possível fornecer `from_id` e `to_id`. A resposta `compact_json` usa arrays paralelos para os campos de cada candle.

- `POST /positions` e `POST /history` recebem, por exemplo, `{"user_balance_id":123,"limit":100,"offset":0}`. Use o ID retornado por `/balances` em vez de `123`.
- `POST /orders` recebe `user_balance_id`, `instrument_types` e `kind`.
- `POST /positions/watch` recebe `{"ids":["id-da-posicao"]}`; acompanhe também eventos `positions-state` e `position-changed`.

## Eventos ao vivo

Abra `ws://127.0.0.1:8000/events` e depois chame `POST /subscriptions` com:

```json
{"name":"candle-generated","version":"1.0","filters":{"active_id":84,"size":1}}
```

O socket local encaminha os eventos recebidos do broker. A assinatura pertence à sessão compartilhada; cancele-a com `POST /subscriptions/cancel` e o mesmo corpo quando não for mais necessária. A fila local mantém até 500 eventos por cliente e descarta o mais antigo se o consumidor não acompanhar. Eventos enviados antes da conexão do cliente local não são armazenados. Assinaturas não são restauradas automaticamente depois de reconectar.

Outros exemplos de nomes incluem `traders-mood-changed`, `position-changed`, `positions-state`, `balance-changed`, `instrument-generated` e `digital-option-client-price-generated`; use os filtros e versões do [relatório](ANALISE_AVALON_HAR.md).

## Operação Blitz

`POST /options/blitz` envia `open-option` versão `2.0`. Os dois sentidos e durações de 5 e 10 segundos foram observados. Exemplo de formato, com valores históricos fictícios para ilustrar o corpo:

```json
{"active_id":84,"option_type_id":12,"direction":"call","expired":1795784837,"expiration_size":5,"price":1.0,"profit_percent":87,"user_balance_id":123}
```

Para uma operação atual, obtenha saldo, ativo, payout e timestamp de expiração válidos da sessão. `expired` é Unix em segundos; `expiration_size` é a duração da operação e é independente da escala dos candles. O servidor pode confirmar expiração diferente da solicitada: consulte a resposta `option` e os eventos `position-changed`. Timeout significa resultado desconhecido; consulte posições antes de decidir se deve enviar novamente. A API não repete automaticamente operações.

As capturas não mostram abertura de ordem digital nem fechamento manual. Essas ações não têm rotas específicas inferidas. `POST /commands` permite enviar qualquer comando conhecido pelo usuário (`{"name":"...","version":"...","body":{}}`) e `/subscriptions` aceita outros eventos; isso não comprova suporte do provedor a comandos não capturados. Códigos retornados pelo broker são preservados; `status` do protocolo não é o status HTTP.

## Testes

```powershell
python -m pytest -q
```

Os testes automatizados usam respostas simuladas e não abrem operações. Veja também [ANALISE_AVALON_HAR.md](ANALISE_AVALON_HAR.md) para inventário e limitações das capturas.
