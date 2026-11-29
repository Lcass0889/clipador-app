# Gravação ao vivo v2: contrato entre motor, desktop e painel

Base: [roteiro-gravacao-ao-vivo.md](roteiro-gravacao-ao-vivo.md). Este arquivo fixa as interfaces para que motor
(`backend/`), desktop (`desktop/src/`) e painel (`frontend/src/`) mudem em paralelo sem se quebrarem.
Decisões tomadas: chat ao vivo só da **Twitch, anônimo e só leitura** (Kick fica para depois); **sem streamlink**
(continua a captura de tela); marcas do chat são **sugestões**, que só viram corte quando o usuário aceita.

## 1. Motor: modelo

`LiveSession` ganha colunas anuláveis (o `_add_missing_columns` cria em bancos antigos):

- `last_seen_at: DateTime | None`: último sinal do desktop (heartbeat, trecho ou marca).
- `clock_anchor: DateTime | None`: hora UTC do instante 0 da gravação, estimada como `agora - elapsed` a cada heartbeat
  (usa a menor estimativa já vista, a de menor atraso). O chat ao vivo usa isto para pôr cada mensagem no relógio da live.
- `chat: JSON | None`: `{platform: "twitch", channel, enabled, status: "off|connecting|live|error", messages, suggestions, error}`.

`status`: `recording | orphan | stopped | interrupted`.
- Na partida do motor, `recover_interrupted()` marca `recording` → `orphan` e **não fecha** trechos abertos.
  Um job `live.orphan_check` (60 s depois) passa para `interrupted` (e fecha os trechos abertos) só as `orphan` cujo
  `last_seen_at` tem mais de 60 s.
- Heartbeat, trecho ou marca de uma sessão `orphan` a volta para `recording`.

Marca (`marks[]`):
```
{n, t, before, after, label, source: "key"|"panel"|"tray"|"chat", client_id,
 status: "suggested"|"waiting"|"extracted"|"clip_ready"|"failed"|"cancelled"|"dismissed",
 score, video_id, error, at}
```
- `before`/`after` por marca (padrão 60/20; limites 5–300 e 3–120).
- `client_id` (texto ≤ 64) torna o POST idempotente: o mesmo `client_id` devolve a mesma marca (`merged: false`, `duplicate: true`).
- `done` antigo é lido como `extracted`.
- Marca nova a menos de `MARK_BEFORE` de uma `waiting` anterior **estende** a anterior (recorte `[min(t)-before, max(t)+after]`,
  adia a extração) e devolve `merged: true`.

## 2. Motor: rotas (`/api/lives`)

| Rota | Corpo | Resposta |
|---|---|---|
| `POST /` | + `chat_channel?: str` (login da Twitch), `chat_enabled?: bool` | `live_out(full)` |
| `POST /{id}/heartbeat` | `{elapsed: float}` | `{status}` (409 se `stopped`/`interrupted` há mais de 12 h) |
| `POST /{id}/resume` | `{}` | `{status:"recording", next_index, offset}`: retoma uma `interrupted`/`orphan` das últimas 12 h |
| `POST /{id}/marks` | `{t, before?, after?, label?, source?, client_id?}` | `{mark, merged, duplicate}`; 409 se a sessão não está gravando |
| `PATCH /{id}/marks/{n}` | `{label?, before?, after?}` | `mark` (before/after só enquanto `waiting`/`suggested`) |
| `DELETE /{id}/marks/{n}` | | `mark` com `cancelled` (cancela o job `live.mark` pendente; se já virou vídeo, o vídeo fica) |
| `POST /{id}/marks/{n}/accept` | | sugestão → `waiting` (enfileira a extração) |
| `POST /{id}/marks/{n}/dismiss` | | sugestão → `dismissed` |
| `GET /{id}/clips` | | `[{...clip_out, live_start, origin: "mark"|"segment", mark_n, video_id}]`, mais novo primeiro |
| `DELETE /{id}/files` | | 409 se houver parte `processing`, marca `waiting`/`extracted` sem corte ou job ativo de vídeo da sessão |

`live_out` ganha: `last_seen_at`, `chat`, `raw_bytes` (bytes dos `seg-*` na pasta), `pending` (partes e marcas ainda sendo cortadas).

Prioridade na fila: etapas de vídeo de marca = 10, de parte = 50, o resto = 100 (inclui `clip.render`).
As partes remontadas (`parte-NNNN.mkv`) passam a morar em `storage.video_dir(video_id)`: apagar a gravação bruta não
apaga a fonte dos vídeos.

## 3. Motor: chat da Twitch (`backend/clipador/livechat/`)

- Começa quando a sessão é criada (ou retomada) com `chat_channel` e `chat_enabled`; para no `stop`/`interrupted`/exclusão.
- `wss://irc-ws.chat.twitch.tv:443`, `NICK justinfan<5 dígitos>`, `CAP REQ :twitch.tv/tags twitch.tv/commands`,
  `JOIN #canal`, PING/PONG, RECONNECT com espera crescente. Nunca envia mensagem ao canal.
- Grava `lives/<id>/chat.jsonl` (`{t, text, u}` com `u` = hash curto do usuário, só para contar pessoas distintas).
- Detector incremental: janela de 10 s, base de 300 s (mediana + MAD), risadas/hype BR (`KKKK`, `KEKW`, `LUL`,
  `CLIPA`, `?????`...), pedidos de "clip". Disparo → `add_mark(source="chat", status="suggested", score)`, com período
  refratário de 45 s e deslocamento de −6 s (o chat ao vivo reage depois do lance).
- A URL do servidor é configurável (`CLIPADOR_TWITCH_IRC_URL`) para os testes usarem um servidor falso local.
- Ao fechar uma parte, a fatia do chat daquela parte vai junto (`chat.json` do vídeo), e a seleção usa como faz com o chat exportado.

## 4. Desktop: estado (`clipador:recording`)

```
status: "idle"|"starting"|"recording"|"reconnecting"|"stopping"
shortcuts: {mark, short, long, undo}   // aceleradores registrados de verdade (null = não registrado)
health: {fps, audioDb, silentFor, frozenFor, black, lastChunkAgo, sizeChanged, encoder: "hardware"|"software"|"unknown",
         codec, keyframeSec, warnings: string[]}
disk: {free, hoursLeft}
rate: bytes por minuto
preview: dataURL JPEG de ~320 px da área da live, a cada ~5 s
lastMark: {n, t, label, merged, state: "sent"|"pending"|"error", message}
pendingMarks: number    // no diário local, ainda não aceitas pelo motor
reconnect: {attempt, nextInMs, reason} | null
```

IPC: `markMoment(opts?: {preset?: "mark"|"short"|"long", label?: string})`, `undoMark()`, `resumeRecording(opts)`
(mesmo formato de `startRecording`, com `sessionId` existente). Atalhos padrão: F8 = 60/20 s, Shift+F8 = 30/10 s,
Ctrl+F8 = 180/30 s, Ctrl+Shift+F8 = desfazer a última marca (10 s).

Diário local `<dados>/lives/<id>/marks.jsonl`, escrito antes do POST, reenviado com o mesmo `client_id` quando o
motor volta (`backend` emite `recovered`) e no `stop`.
