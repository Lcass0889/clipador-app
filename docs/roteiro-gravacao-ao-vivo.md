# Roteiro: "Gravar live" do Clipador em nível profissional

Base dos caminhos: `C:\Clipador`. Este roteiro junta a auditoria já verificada e as pesquisas de mercado, técnica e de skills. Nesta etapa não implementei nem testei nada. Só conferi no disco quatro coisas: o script `smoke` existe (`desktop/package.json` → `electron . --smoke`), o Electron é o `^45.3.1`, as constantes de `backend/clipador/live.py` batem com a auditoria (MARK_BEFORE=60, MARK_AFTER=20, MARK_DELAY=25, MARK_RETRIES=8) e já existe `backend/tests/test_selecao_lives.py`, além de `test_gravacao_live.py`.

---

## 1. Diagnóstico

**O que já está bom:** a captura é local, por tela ou janela, sem baixar nada da plataforma. O F8 é global e o recorte vai de 60 s antes a 20 s depois. As partes têm 10 min com sobreposição e posse por centro. O pipeline completo (whisper, análise, seleção, render vertical com câmera e jogo) roda por parte. O áudio vem sem AEC, NS ou AGC (correto). Os 13 testes de `test_gravacao_live.py` passam.

**O que separa a ferramenta das profissionais** (OBS Replay Buffer, Medal, ClipSpeedAI, Twitch Auto Clips, Cut.Pro):

| Eixo | Clipador hoje | Padrão profissional |
|---|---|---|
| Confiabilidade | Uma queda do backend, da GPU ou da fonte encerra ou corrompe a sessão. As marcas se perdem sem aviso. | A gravação sobrevive: reconecta, retoma e guarda as marcas no disco. |
| Sinais ao vivo | Só o F8 manual. O chat só entra por export, depois da live. | Pico de chat, energia e risada no áudio e atalho, fundidos numa nota. |
| Latência | Marca: 25 s + pipeline inteiro numa fila FIFO sem prioridade. Partes: 12 min ou mais. | Corte do pico em 1 a 3 min, enquanto a live ainda está quente. |
| Visibilidade | "Gravado 0 B" por 10 min. Sem prévia, sem medidor, sem aviso de tela preta ou mudo. | Painel de saúde, miniatura ao vivo, ícone da bandeja com estado. |
| Limpeza do corte | O "plim" do aviso do Windows e o painel do Clipador entram no vídeo. | Confirmação que a captura não pega e janelas excluídas da captura. |
| Fluxo do cortador | Marca sem rótulo, sem desfazer, com janela fixa. Cortes prontos escondidos em outra tela. | Atalhos com categoria e pré/pós, inbox de aprovação, presets por streamer. |

---

## 2. Corrigir agora (bugs e robustez confirmados, em ordem)

Cada item tem um teste. "pytest" significa `cd C:\Clipador\backend; .venv\Scripts\python.exe -m pytest -q tests/test_gravacao_live.py tests/test_selecao_lives.py`. "smoke" significa `cd C:\Clipador\desktop; npm run smoke`, estendido com casos novos (ver o item 2.0).

### 2.0 Pré-requisito de teste: uma fonte sintética dentro do .exe
Isto não corrige bug nenhum, mas sem ele nada de captura se testa de verdade. No modo `--smoke`, `desktop/src/main.js` passa a abrir uma `BrowserWindow` própria e visível ("Clipador · padrão de teste"). Ela desenha um contador de quadros e um relógio em canvas a 30/60 fps e toca um oscilador de 440 Hz com rajadas de ruído em tempos conhecidos. O recorder grava essa janela. Depois, o smoke roda `ffprobe` nos `seg-NNNN.mkv`: duração, keyframes (`-skip_frame nokey`), faixa de áudio e o relógio OCR-free (a cor do quadro codifica o segundo). Tudo acontece dentro do Electron, sem navegador.

### C1. Reinício do backend no meio da live derruba a sessão (L01 + D01), crítico
- **Arquivos:** `backend/clipador/live.py` (`recover_interrupted`, `close_open_segments`, `finalize_segment`, `register_segment`), `backend/clipador/api/lives.py`, `desktop/src/recorder.js`, `desktop/src/main.js` (~658-834 e 1005).
- **Correção:**
  1. Criar a rota `POST /api/lives/{id}/heartbeat`, que grava `last_seen_at` na sessão. `recorder.js` envia a cada 5 s, numa fila própria, fora de `run.chain`.
  2. Na partida, `recover_interrupted()` passa a marcar `status='orphan'` e não fecha trechos `open`. Um job atrasado de 60 s só interrompe as sessões `orphan` sem heartbeat. Qualquer heartbeat, segment ou mark de uma sessão `orphan` a volta para `recording`.
  3. `finalize_segment` só apaga o bruto se `st_size`/`mtime` estiverem parados há mais de 10 s. `register_segment` aceita `closed` sobre `processing`/`closed` com `duration` maior e reenfileira com `replace`.
  4. Desktop: `setPort`, `chooseDataDir`, `installGpuPack` e `restartBackend` lançam `UserError('Pare a gravação antes')` quando `recorder.isActive()`. Em `backend.on('recovered')`, chamar o novo `recorder.resync()`, que reenvia todos os trechos (start, state, duration) e as marcas pendentes (C2).
- **Teste (pytest):** sessão `recording` com trecho aberto → `recover_interrupted()` → status `orphan` e trecho ainda `open` → `POST /marks` responde 2xx e a sessão volta a `recording`. Outro caso: sem heartbeat por mais de 60 s → `interrupted`. **Smoke:** gravar 90 s, matar o processo Python (`backend.child.kill()`), esperar `recovered`, apertar F8 programaticamente (`recorder.mark()`) e conferir pela API que a marca existe.

### C2. Marca que falha aparece como sucesso e não fica no PC (D02 + UX-07 + UX-18)
- **Arquivos:** `desktop/src/recorder.js` (`mark`, `_post`), `backend/clipador/live.py` (`add_mark`), `frontend/src/pages/Recording.tsx` (~346-347, 394).
- **Correção:**
  1. Diário local `<pasta>/lives/<id>/marks.jsonl`, escrito **antes** do POST (`{t, label, before, after, state:'pending'}`).
  2. Marcas numa fila própria (não atrás dos POSTs de trecho), com novas tentativas em segundo plano, reenvio em `recovered` e no `stop`.
  3. `add_mark` devolve `{mark, merged: bool}`. O aviso e o contador saem só depois de 2xx: "Momento nº 7 marcado em 1:02:03", "Juntado ao momento de 1:02:01" ou "Marcado no PC, enviando…". Em 409/404 lançar `UserError`.
  4. O card "Momentos" usa `live.marks.length` do backend.
  5. Texto: "o recorte começa em ~30 s; o corte fica pronto em alguns minutos" (D13).
  6. Na tela, mostrar `detail.error` num `Notice tone='warn'`.
- **Teste:** pytest para `add_mark` com merged=True abaixo de 15 s. Smoke: backend parado → F8 → linha em `marks.jsonl` com `pending` → backend volta → `sent`, e a marca aparece na API.

### C3. O som e o balão do aviso entram no corte (D03 + D10 + UX-24)
- **Arquivos:** `desktop/src/notifier.js:57`, `desktop/src/recorder.js:396`, `desktop/src/main.js` (janelas).
- **Correção:** `new Notification({ silent: true, … })` sempre que `recorder.isActive()`. Com fonte `screen:`, nenhum toast visual: a confirmação do F8 passa a ser o ícone da bandeja piscando (C9). `mark(origin)`: pelo painel, só o toast do React. `mainWindow.setContentProtection(true)` enquanto grava fonte `screen:` (vira WDA_EXCLUDEFROMCAPTURE no Win10 2004+). Ser honesto na UI: o menu da bandeja e os toasts do Windows não ficam protegidos.
- **Teste:** smoke com fonte `screen:` → F8 → no áudio do trecho, sem pico em t±1 s (comparar o RMS com o oscilador conhecido). O `setContentProtection` só se confere visualmente numa gravação de tela inteira com o painel aberto: listar como **verificação manual** no relatório.

### C4. "Liberar espaço" apaga a fonte dos vídeos das partes (UX-03 + L11)
- **Arquivos:** `backend/clipador/live.py:182/215` e `remove_files`, `backend/clipador/api/lives.py:185`, `Recording.tsx:552-572`.
- **Correção:** em `finalize_segment`, mover `parte-NNNN.mkv` para `storage.video_dir(video_id)`, como já se faz com a marca (live.py:339-342). Assim `remove_files` só apaga os brutos `seg-*.mkv`. `delete_files` responde 409 se houver parte `processing`, marca `waiting` ou job ativo de vídeo da sessão. O confirm passa a mostrar quanto espaço libera e o texto verdadeiro.
- **Teste (pytest):** finalizar parte → `Video.path` fora de `lives/<id>` → `remove_files` → arquivo do vídeo existe e `render` não lança `PermanentError`. Com job pendente → 409.

### C5. Queda da fonte ou da GPU encerra a live sem retomada (D04 + UX-04 + UX-19)
- **Arquivos:** `desktop/src/recorder.js` (263-269, 318-322), `desktop/src/recorder/recorder-page.js` (98, 130-134, 154-155), `api/lives.py`, `Recording.tsx`.
- **Correção:** um novo estado `reconnecting`, com a sessão viva no backend (o heartbeat continua). Recriar a janela oculta ou o MediaRecorder com tentativas em 2, 5, 15 e 30 s. Se a fonte sumiu, procurar em `desktopCapturer.getSources` uma janela com o mesmo título ou com prefixo do domínio. Não achando, avisar com "Escolher outra janela / Encerrar" e esperar até N minutos. Manter `nextIndex` e usar o relógio da sessão para o `start` do trecho novo. Ouvir `app.on('child-process-gone')` (tipo `GPU`). `rec.start()` dentro de try/catch (D16). Criar `POST /api/lives/{id}/resume`. A sessão `interrupted` das últimas 12 h ganha o aviso persistente "Continuar esta gravação" (UX-19).
- **Teste:** smoke → fechar a janela de padrão de teste no meio → estado `reconnecting` → reabrir janela com o mesmo título → trechos continuam com índice seguinte e mesma sessão. Outro caso: `webContents.forcefullyCrashRenderer()` na janela oculta → reconecta.

### C6. A marca não tem prioridade na fila (L02)
- **Arquivos:** `backend/clipador/pipeline.py` (144/228/265/324/471), `backend/clipador/live.py:149/244`, `backend/clipador/jobs/queue.py:119`.
- **Correção:** helper `_prio(video_id)`, que lê `summary.live.kind`: marca=10, parte=50, resto=100. Passar `priority=` em `start_pipeline`, em todo `enqueue` de etapa e em `clip.render`, e em `live.mark`.
- **Teste (pytest, `test_queue.py`):** duas cadeias enfileiradas (parte primeiro, marca depois). `claim()` sempre devolve a etapa da marca primeiro e a marca chega a `render` antes da parte.

### C7. Exclusão e posse das marcas erradas (L04 + L07 + L05)
- **Arquivos:** `backend/clipador/live.py:348-370` (`select_context`), `backend/clipador/pipeline.py:388-423`, `backend/clipador/ai/selection.py:803` (`_pick`).
- **Correção:**
  1. `forced` só para marcas dentro da posse. `exclude` para toda marca não falha cuja janela intersecta `[0, duration]` (L04).
  2. Passar `exclude` e `own=(lo,hi)` para `select_clips` e filtrar candidatos **antes** do `_pick` (L07).
  3. A marca ganha os estados `extracted` → `clip_ready` | `failed`. Um `FAILURE_HOOK` (queue.py:309) e um gancho no fim de select/render do vídeo `kind='mark'` sem corte marcam `failed` e reenfileiram `video.select` da parte dona. `select_context` só exclui marcas com Clip existente e trata `waiting` como forçada (L05).
- **Teste (pytest):** marca em own_to−5 e em own_from+5 → exclude nas duas partes. Parte com marca e want=2 entrega 2 cortes. Pipeline da marca forçado a falhar → marca `failed` → parte reselecionada com a marca forçada.

### C8. Marcas próximas geram cortes repetidos (L06)
- **Arquivo:** `live.py:233-245` (`add_mark`).
- **Correção:** se `|t − m.t| < MARK_BEFORE` e a marca anterior ainda está `waiting`, estender a anterior (`t_list`, recorte `[min−60, max+20]`, adiar o `run_after`). Se já foi extraída, a nova recebe `exclude` da janela anterior.
- **Teste:** marcas a 30 s → um único vídeo de marca e um corte.

### C9. Painel e bandeja sem estado vivo (UX-01 + D07 parcial + D15 + UX-22 parcial)
- **Arquivos:** `recorder.js:361` (`_onChunk`), `tray.js:20-35`.
- **Correção:** `_emit` com limite de 1 a cada 2 s em `_onChunk` (bytes, taxa MB/min, `lastChunkAt`). Ícone da bandeja em 3 variantes (gravando vermelho, aviso amarelo, encerrando cinza) e `mainWindow.setOverlayIcon`. Tooltip "Gravando <título> · 3:41:22 · 12 momentos". "Parar gravação" na bandeja pede confirmação com `dialog.showMessageBox` (foco em "Continuar gravando") e fica separada de "Marcar" (UX-13). No `SessionDetail`, usar `state.shortcut`.
- **Teste:** smoke → em 5 s de gravação o estado emitido já tem `bytes > 0`. Ler o ícone atual da bandeja via o objeto `tray` no modo smoke.

### C10. Suspensão e bloqueio de tela (D05 + D17)
- **Arquivos:** `recorder.js` (start, `_finish`, `_teardown`), `main.js:514-517`.
- **Correção:** `powerSaveBlocker.start('prevent-app-suspension')` enquanto `status !== 'idle'`. Eventos `powerMonitor`: `lock-screen` dispara aviso no painel e na bandeja ("a captura de tela inteira grava a tela de bloqueio"). `suspend` fecha os trechos abertos e marca o buraco, `resume` abre trecho novo. `session-end`/`shutdown` fazem um stop rápido que grava `segments.json` local. Trocar `Date.now()` por relógio monotônico (`performance.now()` ancorado no início).
- **Teste:** smoke chama os handlers diretamente (`powerMonitor.emit('suspend')`/`'resume'`) e confere trechos fechados e abertos, e `powerSaveBlocker.isStarted(id)`.

### C11. Pequenos de baixo risco (no mesmo lote)
- `AreaPicker.tsx:41`: começar a desenhar só depois de 8 px de arrasto. Botão "Voltar à área anterior" (UX-14).
- `ipc.js:65`: validar `overlapSeconds < segmentSeconds/2` (D11).
- `recorder.js:366`: monitorar `writableLength`, avisar acima de 256 MB. Pedaço perdido vira `warning` + `{damaged:true}` no POST (D16).
- `live.py:270/318`: só `state=='open'` conta como aberto (L17).
- `live.py`: `BEGIN IMMEDIATE` em `_set_segment`, `_set_mark`, `register_segment` e `add_mark` (L18).
- `recorder.js:29` e `live.py`: descartar a sobra abaixo de `overlap/2`. `finalize_segment` pula o pipeline se `own_to <= own_from` (L19).
- `Recording.tsx:198`: falha ao iniciar chama `api.deleteLive` em vez de `stopLive`. "Cancelar" durante `starting` (UX-26).
- `Recording.tsx:70`: o histórico consulta no ritmo lento durante a gravação. `_videos` passa a filtrar por `session_id` (UX-28).
- **Teste:** pytest com um caso de cada item de backend. O AreaPicker se confere no smoke do painel, se houver harness Playwright `_electron` (ver as skills).

---

## 3. Recursos profissionais em ondas

### Onda 1: maior impacto e menor esforço (cabe numa sessão, depois do item 2)

**1.1 Keyframes regulares + diagnóstico do codificador** (D08, L09)
- **O que é:** `videoKeyFrameIntervalDuration: 2000` no `new MediaRecorder` (`recorder-page.js:131`, sem passar o `Count` junto), mime `avc1.640033` (High) com queda para `avc1`. `VideoEncoder.isConfigSupported({hardwareAcceleration:'prefer-hardware'})` informa no `started` "Codificador: placa de vídeo / processador", e aparece aviso quando cair para VP8/VP9.
- **Por que importa:** é a base do corte rápido (cortar com `-c copy`) e do gravador único (Onda 3). Também evita sobrecarga silenciosa em PC sem hardware.
- **Riscos:** o Electron 45 pode ignorar a opção (não confirmado), e keyframe a cada 2 s custa um pouco de bitrate.
- **Teste:** smoke + `ffprobe -select_streams v -skip_frame nokey -show_entries frame=pts_time -of csv seg-0000.mkv` → intervalo ≤ 2,5 s. O resultado do teste decide se o item 2.2 usa `-c copy`.

**1.2 Painel de saúde da captura** (UX-02, D07, UX-16, D12 parcial, D15)
- **O que é:** em `recorder-page.js`, um `AnalyserNode` no áudio (RMS a cada 1 s) e `requestVideoFrameCallback` num `<video>` oculto (fps real). Eventos `mute`/`unmute` da faixa. Miniatura de 320 px a cada 5 s, já recortada pela área, com luminância média e diferença para o quadro anterior. Tamanho real do quadro medido a cada 5 s, com aviso quando a proporção mudar. Regras: mais de 5 s sem pedaço, fps abaixo de 5 por mais de 10 s, menos de −60 dBFS por mais de 30 s, preto ou congelado por mais de 60 s. Disco: guardar o `statfs` do `_checkDisk` e mostrar "livre ≈ X h nesta qualidade" no formulário e no painel. Novo bloco "Saúde" no `LivePanel` (`Recording.tsx`), usando o `Meter` de `ui.tsx`. O aviso também vai para a bandeja, com ícone amarelo.
- **Por que importa:** numa live de 6 h, uma aba mutada, uma tela preta ou a janela minimizada hoje só aparecem quando o corte sai vazio.
- **Riscos:** custo de CPU baixo (grabFrame a cada 5 s). O `track.stats` pode não existir: usar rVFC.
- **Teste:** smoke com o padrão de teste: (a) silenciar o oscilador por 35 s → `warning` de silêncio; (b) congelar o canvas → `warning` de congelado; (c) `win.setSize` → `warning` de tamanho; (d) minimizar a janela-fonte → fps cai e chega o aviso.

**1.3 Marca profissional: pré/pós, rótulo, desfazer, atalhos configuráveis** (D14, UX-05, UX-23, UX-29)
- **O que é:** `mark({before, after, label, origin})` com IPC de aridade 1 (`ipc.js:121`). Predefinições: F8 = 60/20 s, Shift+F8 = 30/10 s, Ctrl+F8 = 3 min, e um par início/fim. "Desfazer última marca" por 10 s (atalho e bandeja). `DELETE /api/lives/{id}/marks/{n}` cancela o job `live.mark` pelo `dedupe_key`. `PATCH` com `{label, before, after}`. `POST /marks/{n}/extend` recorta de novo a partir da parte. Atalhos em Configurações com "Testar tecla" (`globalShortcut.register` + `isRegistered`). O rótulo entra em `summary.live.label`, que serve de dica para título e gancho em `ai/selection.py`. Em `MarkRow`: rótulo inline, desfazer, mais nova primeiro, contêiner com rolagem e etapa e progresso do vídeo (UX-17).
- **Por que importa:** é o fluxo diário do cortador. Os atalhos com categoria são o diferencial de Medal e Streamlabs.
- **Riscos:** conflito de tecla com jogos e OBS, resolvido pela configuração.
- **Teste:** pytest: criar → apagar com `waiting` (job cancelado, nenhum vídeo); `extend` gera arquivo de 180 s; MARK_BEFORE por marca respeitado em `extract_mark`. Smoke: Shift+F8 via `recorder.mark({before:30,after:10})` gera corte de cerca de 40 s.

**1.4 Chat da Twitch ao vivo (só leitura) virando marcas sugeridas** (L13, L12)
- **O que é:** `backend/clipador/livechat/twitch.py`, uma tarefa assíncrona por sessão: `wss://irc-ws.chat.twitch.tv:443`, `CAP REQ :twitch.tv/tags twitch.tv/commands`, `NICK justinfan#####`, `JOIN #canal`, PING/PONG, RECONNECT com backoff. Grava `chat.jsonl` em `lives/<id>/` com `t_local` (relógio da sessão), texto e hash do usuário (só para contar usuários distintos, nunca o user_id cru). Detector incremental reaproveitando `chat.py` (`WINDOW_S=10`, `BASELINE_S=300`, `LAUGH_RE`/`HYPE_RE`), com EWMA/z-score e dicionário BR (KKKK, KEKW, CLIPA, "?????", emotes do canal). Disparo: z > 3 por 3 s ou mais E usuários distintos acima do piso, ou 3 ou mais "clip" em 15 s, com refratário de 45 s. Isso vira `add_mark(source='chat', state='suggested', score)`. Sugestões **não forçam** corte: entram como candidatas fortes na parte, e aparecem no painel com "Cortar agora" e "Ignorar". Ao fechar uma parte, o `chat.json` fatiado vai para `storage.video_dir` (resolve L12 para a Twitch). Offset inicial de 6 s (o chat ao vivo atrasa menos que os 18 s do export). O canal vem do projeto (`brand.streamer`) ou de campo no formulário.
- **Por que importa:** é o sinal número 1 de corte de live BR e o recurso que mais falta hoje.
- **Riscos:** o `justinfan` não é documentado e pode quebrar sem aviso (por isso o EventSub oficial fica na Onda 3 e na decisão 1). Developer Agreement: guardar o mínimo e apagar junto com a sessão, sem perfis de usuário. Uma conexão, um canal, só leitura, nunca enviar mensagem.
- **Teste (pytest, sem rede):** (a) parser de linhas IRC reais em fixture `tests/fixtures/twitch_irc.txt` (tags, emotes, PING); (b) servidor WebSocket falso local (`websockets.serve` em 127.0.0.1) tocando 10 min de chat sintético com rajada conhecida em t=300 s → exatamente 1 marca `suggested` em 300±10 s; (c) RECONNECT e queda → reconecta. Teste ao vivo em canal público real fica como **manual e opcional**, declarado como tal.

**1.5 Cortes da live dentro do painel** (UX-06, UX-08)
- **O que é:** `GET /api/lives/{id}/clips` (Clips de todos os vídeos da sessão, com `live_start = offset + clip.start`, origem marca/parte/chat, status). No `LivePanel`, a seção "Cortes desta live" com o `ClipCard` existente, a mais nova primeiro, selo "novo", Aprovar/Rejeitar (`approveClip`/`rejectClip` de `api.ts`) e atalhos de teclado (A/R/espaço). Ao parar, aparece o painel "Live encerrada" (partes X/Y cortadas, lista de cortes, Liberar espaço só quando tudo terminar) no lugar do formulário vazio.
- **Por que importa:** fecha o ciclo pegar → postar enquanto a live ainda está quente.
- **Riscos:** nenhum relevante. Manter a aprovação humana: com projeto `mode='auto'`, mostrar aviso já no formulário (UX-12).
- **Teste:** pytest da rota (dois vídeos com offsets → `live_start` correto e ordenação). Smoke: gravação curta → um corte pronto aparece em `/api/lives/{id}/clips`.

### Onda 2

**2.1 Pico de áudio ao vivo + fusão de sinais + linha do tempo** (L13, L14)
- **O que é:** um AudioWorklet em `recorder-page.js` com loudness momentânea (janela de 400 ms, K-weighting opcional) e centróide espectral, enviado a cada 1 s pelo IPC → `POST /api/lives/{id}/signals`. Uma série por sessão (`signals.jsonl`). Grito: M > baseline + ~9 dB por 0,5 s ou mais. Correlação cruzada chat × áudio para refinar o offset do chat em [2, 20] s. Nota combinada (pesos por projeto) alimentando `select_context` e `ai/selection.py` ("aqui o chat explodiu 6x e houve risada"). `GET /api/lives/{id}/timeline`, com partes, posse, marcas, sugestões, cortes, buracos, `duplicado_de` e a curva de calor no painel.
- **Riscos:** alertas de doação e música geram falso positivo (o áudio é sinal fraco e só soma com o chat). O loopback pega outros sons do PC (2.6 e Onda 3).
- **Teste:** um arquivo `.wav` sintético com rajada conhecida, tocado na janela de teste do smoke → pico em ±1 s. Pytest da fusão com séries sintéticas.

**2.2 Trilho rápido para marcas** (L10, L09, D13, L08)
- **O que é:** se 1.1 confirmar keyframes, `extract_mark` corta com `-c copy` assim que o arquivo passa de t+20 (checar com probe e reagendar sem rodar o ffmpeg). Pipeline enxuto para `kind='mark'`: pular `ensure_fresh_references` e o LLM de candidatos (só a marca forçada e o texto do gancho), reaproveitar game, facecam e `cam_rect` da primeira parte (`LiveSession.capture`), e não descarregar whisper nem Ollama enquanto houver sessão `recording` (`pipeline.py:246/256`). Lane própria `live` para `live.mark`, que nunca espera a remontagem. Com área, guardar o crop em `summary.live.crop` e aplicar no render, em vez de recodificar a parte inteira (L08). Estimativa real por marca no painel.
- **Riscos:** com whisper sempre carregado, a VRAM fica ocupada durante a live. Limitar quando a GPU for pequena.
- **Teste:** pytest com tempos falsos (sem whisper real), checando a ordem das etapas e os pulos. Medição real de "F8 → corte pronto" no smoke, registrada no log e relatada com o número medido.

**2.3 Chat do Kick + chat exportado anexado à sessão** (L12, UX-20)
- **O que é:** o processo principal do Electron busca `kick.com/api/v2/channels/{slug}` via `net.fetch` (pilha do Chromium) e passa o `chatroom.id` ao backend. Fallback: colar o id. O backend conecta no Pusher público (`chatrooms.<id>.v2`, `App\Events\ChatMessageEvent`, JSON decodificado duas vezes, APP_KEY configurável). O mesmo detector de 1.4. `POST /api/lives/{id}/chat` para o export (YouTube e outros), com offset informado ou sugerido. Fatia por parte e reenfileira `video.select(replace=True)`.
- **Riscos:** endpoint interno, não oficial, pode quebrar e pode cair no desafio do Cloudflare (não contornar). Os ToS do Kick não foram verificados: ver a decisão 1.
- **Teste:** fixture de mensagens Pusher reais + servidor WS falso, igual a 1.4. Pytest do fatiamento do export com offsets conhecidos.

**2.4 Presets por streamer e formulário inteligente** (UX-10, UX-11, UX-12, UX-15, UX-21, UX-25)
- **O que é:** `prefs.live_capture` no projeto (`source_hint`, área, crop, qualidade, partes, atalhos, canal do chat). Auto-seleção da janela cujo título bate com twitch.tv/kick.com/youtube e com o streamer ("Parece a live"). Miniaturas atualizadas a cada 5 s. Passo a passo do player pop-out. Retângulo "Câmera do streamer" no AreaPicker, salvo como `cam_rect` relativo à área. Caixa de direitos vinda de `prefs.source_rights`. Resumo do modo de publicação. Título "<streamer> · 17/11". Bandeja em idle com "Gravar <streamer>".
- **Teste:** pytest de persistência das prefs. A auto-seleção de fonte usa a janela de teste com título "gaules - Twitch" no smoke.

**2.5 Dedupe entre partes e posse dinâmica** (L03, L16)
- **O que é:** posse pelo instante-âncora (pico ou `proposed` da IA) e não pelo centro já ajustado. `kept_ranges` inclui cortes das partes vizinhas em tempo da live. A posse efetiva é recalculada na seleção quando o vizinho falhou.
- **Teste (pytest):** duas partes sintéticas com o mesmo pico em own_to±3 s → exatamente um corte. Vizinho em `error` → a parte assume a faixa.

**2.6 Live inteira emendada + passe pós-live** (L15, UX-09)
- **O que é:** job `live.join` (lane light, baixa prioridade, depois de parar), com concat demuxer usando `inpoint`/`outpoint` na posse e `-c copy` (com keyframes da Onda 1) ou NVENC. Cria um `Video kind='full'` sem seleção automática. Na tela, "Gerar corte longo" com intervalo. O passe pós-live roda a seleção de "histórias" sobre o vídeo inteiro.
- **Teste:** pytest com três partes curtas geradas por `ffmpeg -f lavfi testsrc` → duração = soma das posses ±0,1 s, sem quadro repetido (comparar hash de quadros na emenda).

### Onda 3

- **Gravador único em vez de dois codificadores sobrepostos** (D11): um MediaRecorder contínuo com keyframes de 2 s, em arquivos rotativos. As partes viram janelas lógicas cortadas com `-c copy`. Mais adiante, WebCodecs + muxer Matroska (GOP e keyframe forçado no F8). Normalização para CFR e `aresample` no render final. *Teste:* smoke de 30 min com medição de CPU e GPU (`process.getCPUUsage`, `app.getGPUInfo`) antes e depois, e nenhum quadro duplicado entre partes.
- **Áudio por processo** (D09): helper nativo (N-API ou exe pequeno) com `AUDIOCLIENT_PROCESS_LOOPBACK` no PID do navegador da janela escolhida (Win10 20348+/Win11), com o loopback total como alternativa e aviso de `devicechange`. *Risco:* esforço grande e código nativo para assinar e empacotar. *Teste:* tocar dois osciladores em processos diferentes → só o do alvo aparece no trecho.
- **Transcrição incremental** durante a gravação (janelas de 30 s com 5 s de sobreposição, regra LocalAgreement). A parte fechada lê a transcrição pronta, e frases-gatilho ("clipa isso", "isso vai pro corte") viram sinal. *Risco:* disputa de GPU com a captura. Medir o RTF na máquina antes de ligar por padrão.
- **Chat oficial e metadados:** Twitch EventSub `channel.chat.message` com OAuth (`user:read:chat`) como fallback do `justinfan`. YouTube `liveChatMessages` (decisão de cota). Twitch Get Clips **só como metadado** (votos da audiência). Comando `!clip` de usuários confiáveis.
- **Monitor de canais:** aviso na bandeja quando o streamer seguido entra ao vivo (Get Streams/Kick), abrindo a gravação com o preset. Iniciar sozinho só se a janela da live já estiver aberta.
- **Motor opcional ffmpeg `ddagrab`/`gfxcapture` + NVENC:** só se a Onda 3 mostrar que o MediaRecorder não aguenta 1080p60. Exige ffmpeg 8.1+ e áudio separado.

---

## 4. Skills

**Instalar** (em `C:\Clipador`, em ordem de valor):
```
npx -y skills add levizdev/clip-hunter --skill clip-hunter
npx -y skills add 0xsline/openchatcut --skill livestream-to-clips
npx -y skills add changan1995/randomaiskills --skill stream-highlight-scoring
npx -y skills add josiahsiegel/claude-plugin-marketplace --skill ffmpeg-hardware-acceleration
npx -y skills add voidmatcha/frontend-niche-skills --skill media-capture-device-contracts
npx -y skills add leonxlnx/earshot --skill earshot
npx -y skills add agentmemoir/skills --skill python-subprocess-and-concurrency
npx -y skills add agents-inc/skills --skill desktop-security-electron
```
Opcional: `npx -y skills add biw/skills --skill electron-flamegraph`.

**Não instalar:** `twitch-chat-scraper` (o SKILL.md manda o agente instalar o BrowserAct sozinho), `hotclip`, `twitch-api` (scavio), `video-highlight-extraction`, `youtube-live-chat`, `obs-websocket`, `twitch-webhooks` e `kick-clip-downloader`.

**Criar:** uma skill própria, `C:\Clipador\.claude\skills\clipador-gravacao-live`, com `anthropic-skills:skill-creator`. Ela junta os contratos de `recorder.js`, `live.py` e `chat.py`, a fonte sintética do smoke e os limiares calibrados. Nenhuma skill pública cobre chat ao vivo por WebSocket nem desktopCapturer + MediaRecorder.

**Qual skill consultar em cada item:**

| Item | Skills |
|---|---|
| C1, C2, C5, C9, C10, 1.3 | `electron-best-practices` (globalShortcut, Tray, IPC, Playwright `_electron`), `native-feel-cross-platform-desktop` (janela oculta e throttling, bandeja, atalho global), `media-capture-device-contracts` (diferença entre ended e muted) |
| C3, C11 | `native-feel-cross-platform-desktop`, `desktop-security-electron` (permission handlers da janela de captura) |
| C4, C6, C7, C8, 2.5 | `fastapi`, `python-subprocess-and-concurrency` (adaptar ao Windows) |
| 1.1, 2.2, 2.6, Onda 3 (gravador) | `ffmpeg`, `ffmpeg-hardware-acceleration` |
| 1.2, 2.1 | `media-capture-device-contracts`, `stream-highlight-scoring` (viés do baseline no início), `earshot` (verificar LUFS e risada nos cortes, só no desenvolvimento) |
| 1.4, 2.3 | `clip-hunter` (z-score robusto mediana+MAD, chat forte e loudness fraco), `stream-highlight-scoring`, `fastapi` (SSE para empurrar sugestões ao painel) |
| 1.5, 2.1 (seleção) | `livestream-to-clips` (registro de evidências, rejeição antes do ranking), `hook-writer`, `viral-video-hooks-retention` |
| Transcrição incremental | `faster-whisper` (usar só large-v3/turbo multilíngue, nunca distil; scripts bash não se aplicam), `stream-highlight-scoring` (DLLs CUDA no Windows) |
| Render dos cortes | `caption-animation`, `short-editing` (QC de −14 LUFS e área segura) |
| Empacotar helper nativo e ffmpeg | `electron-builder` |
| Engasgo no processo principal | `electron-flamegraph` |

---

## 5. Decisões que dependem do usuário

1. **Leitura de chat ao vivo:** só a Twitch anônima (`justinfan`: sem login, mas não documentada e pode parar sem aviso) ou também EventSub oficial com a conta Twitch conectada (estável, exige registrar o app e OAuth)? E aceitar o Kick pelo Pusher não oficial (pode quebrar, ToS não verificado)? Recomendação: Twitch anônima agora, EventSub como reserva, Kick como opção ligável e marcada "experimental".
2. **Captura de tela ou streamlink:** manter a captura de tela (recomendado: não contorna proteção da plataforma e já funciona) ou oferecer streamlink como modo opcional? Prós do streamlink: qualidade original, CPU quase zero, sem som do PC no corte, funciona minimizado. Contras: tratado como violação dos Termos da Twitch e do YouTube, risco de bloqueio e de imagem para um produto pago, e mais um binário para manter.
3. **Marcas automáticas (chat e áudio):** só sugerir, com o usuário aprovando no painel (recomendado no começo, para calibrar por streamer), ou virar corte sozinhas como o F8? E, em projeto `mode='auto'`, os cortes da live podem ser publicados sem revisão durante a live?