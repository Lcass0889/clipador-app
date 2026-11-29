# Clipador para Windows — contrato técnico do app desktop

Documento único que liga as três partes: **casca Electron** (`desktop/`), **backend** (`backend/clipador`)
e **painel** (`frontend/`). Quem altera um lado mantém este arquivo atualizado.

## 1. Visão geral

```
Clipador.exe (Electron, processo principal)
 ├─ inicia o backend:  runtime\python\python.exe -m clipador.main   (FastAPI + worker + agendador)
 ├─ espera GET /api/health responder
 ├─ abre a janela em http://localhost:<porta>/  (o painel React servido pelo próprio backend)
 ├─ bandeja do Windows, notificações nativas, início com o Windows
 └─ ao sair: encerra a árvore de processos do backend (a fila retoma sozinha na próxima abertura)
```

Não há lógica de negócio no Electron: ele é janela, ciclo de vida e integração com o Windows.
O painel só existe dentro da janela do programa: o backend recusa pedidos que não venham dela (seção 10).
Rodar o backend sozinho, sem o Electron, é apenas um recurso de desenvolvimento e de testes.

## 2. Layout empacotado (`resources/`)

```
resources/
  app.asar                      código do Electron
  runtime/python/               CPython 3.12 relocável (python-build-standalone, instalado com `uv python install`)
                                + msvcp140.dll e msvcp140_1.dll (Visual C++), usadas pela transcrição
  runtime/site-packages/        dependências Python (SEM os pacotes nvidia-*)
  runtime/ffmpeg/ffmpeg.exe     + ffprobe.exe
  app/backend/clipador/         pacote Python
  app/backend/assets/           fontes e modelo de rosto
  app/frontend/dist/            painel compilado
```

`ROOT_DIR` do backend (`config.py`, `parents[2]`) passa a ser `resources/app`, então fontes, modelos e
`frontend/dist` são encontrados sem mudança de código.

Em desenvolvimento (`npm run dev` em `desktop/`), o Electron usa `backend\.venv\Scripts\python.exe`, com
`cwd = backend` e a raiz do repositório no lugar de `resources/app`.

## 3. Variáveis de ambiente que o Electron passa ao backend

| Variável | Valor |
|---|---|
| `CLIPADOR_DESKTOP` | `1` |
| `CLIPADOR_HOST` | `127.0.0.1` |
| `CLIPADOR_PORT` | porta configurada (padrão `8000`) |
| `CLIPADOR_BASE_URL` | `http://localhost:<porta>` |
| `CLIPADOR_DATA_DIR` | pasta de dados (padrão `%LOCALAPPDATA%\Clipador\data`) |
| `CLIPADOR_ENV_FILE` | `<pasta de dados>\config.env` (chaves salvas pelo formulário do app) |
| `CLIPADOR_FFMPEG_PATH` / `CLIPADOR_FFPROBE_PATH` | binários embutidos, quando existem |
| `CLIPADOR_GPU_DIR` | `%LOCALAPPDATA%\Clipador\gpu` (pacote opcional de aceleração NVIDIA) |
| `CLIPADOR_EMBED_WORKER` | `1` |
| `PYTHONPATH` | `runtime\site-packages;app\backend` (empacotado) |
| `PYTHONNOUSERSITE`, `PYTHONUTF8`, `PYTHONIOENCODING` | `1`, `1`, `utf-8` |
| `PYTHONUNBUFFERED` | `1` (as linhas do backend chegam ao log na hora) |
| `HF_HUB_DISABLE_SYMLINKS_WARNING` | `1` |

O restante do ambiente do usuário é repassado como está, menos `PYTHONHOME` e `PYTHONSTARTUP`, que são removidas.

A porta é **fixa** porque os URIs de redirecionamento do OAuth são cadastrados nas plataformas
(`http://localhost:8000/api/oauth/<plataforma>/callback`). Se a porta estiver ocupada por outro programa,
o app mostra o erro e como trocar a porta; não escolhe outra sozinho.

O backend escuta só em `127.0.0.1`, mas `localhost` também resolve para `::1`. Por isso o Electron fixa o nome
em IPv4 antes de o app ficar pronto (`app.commandLine.appendSwitch("host-resolver-rules", "MAP localhost 127.0.0.1")`):
outro programa que abra `[::1]:<porta>` não recebe os pedidos da janela, da bandeja nem das notificações.
A origem continua `http://localhost:<porta>`, então cookies, checagem de origem e URIs do OAuth não mudam.

## 4. Backend: o que muda no modo desktop

### 4.1 Arquivo de configuração na pasta de dados
`Settings` lê, nesta ordem (o último vence): `ROOT_DIR/.env` e, se definido, `CLIPADOR_ENV_FILE`.

### 4.2 `GET /api/settings/integrations` e `PUT /api/settings/integrations` (exigem login)
Formulário de chaves e ajustes, para o usuário não precisar editar arquivo.

```jsonc
// GET -> 200
{
  "env_file": "C:\\...\\config.env",        // onde as chaves ficam gravadas
  "writable": true,
  "groups": [
    { "key": "youtube_research", "label": "Pesquisa de referências (YouTube)", "help": "…", "doc_anchor": "…",
      "fields": [
        { "key": "CLIPADOR_YOUTUBE_API_KEY", "label": "Chave da API", "secret": true,
          "configured": true, "value": null, "placeholder": "", "type": "text" }
      ] }
    // grupos: youtube_research, youtube_oauth, instagram_oauth, tiktok_oauth, ai, processing, limits
  ]
}
// PUT body: { "values": { "CLIPADOR_YOUTUBE_API_KEY": "abc", "CLIPADOR_TIKTOK_CLIENT_SECRET": null } }
//   string = gravar; null ou "" = remover do arquivo; chave ausente = não mexer.
//   Só chaves da lista permitida; qualquer outra -> 400.  Resposta: o mesmo formato do GET.
```

- Campos `secret: true` **nunca** devolvem o valor (`value: null`), só `configured`.
- Campos não secretos devolvem `value` (ex.: modelo, limites, provedor).
- `type`: `text` | `number` | `select` (com `options: [{value,label}]`); campos `number` trazem também `min` e `max`.
- Cada campo traz ainda `help` (texto de ajuda), `in_file` (a chave está gravada no arquivo), `overridden`
  (uma variável de ambiente real com o mesmo nome vence o arquivo; `overridden_by_env` é o mesmo dado) e
  `notice` (o aviso pronto para esse caso, ou vazio).
- No PUT, campos `number` também aceitam número no lugar da string.
- Depois de gravar, o backend recarrega as configurações sem reiniciar.

### 4.3 `GET /api/settings` ganha
```jsonc
"desktop": true,                         // CLIPADOR_DESKTOP=1
"gpu": { "device_count": 1, "cuda_libs": true, "nvenc": true, "gpu_dir": "C:\\...\\gpu",
         "detail": "Transcrição na GPU e codificação NVENC ativas." }
// gpu_dir é null quando CLIPADOR_GPU_DIR não está definido (backend iniciado sem o Electron, em desenvolvimento).
```

### 4.4 OAuth no desktop
A autorização acontece no **navegador padrão** (o Google bloqueia login dentro de janelas embutidas).
Com `CLIPADOR_DESKTOP=1`, `GET /api/oauth/{plataforma}/callback` responde com uma página HTML simples
("Conta conectada — pode fechar esta aba e voltar ao Clipador", ou o erro), em vez de redirecionar para `/contas`.
Sem o Electron (desenvolvimento) o redirecionamento continua igual.

### 4.5 Demais ajustes
- `transcribe._add_cuda_dll_dirs()` também procura DLLs em `CLIPADOR_GPU_DIR\nvidia\*\bin`.
- Cabeçalho `Content-Security-Policy` nas respostas HTML:
  `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https://i.ytimg.com https://*.ggpht.com; media-src 'self' blob:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`.
- A checagem de origem (CSRF) continua valendo: o painel é servido da mesma origem.

## 5. Preload: `window.clipador` (só existe no app desktop)

```ts
interface ClipadorDesktop {
  isDesktop: true;
  version: string;
  getState(): Promise<DesktopState>;
  setAutoStart(enabled: boolean): Promise<DesktopState>;      // iniciar com o Windows
  setCloseToTray(enabled: boolean): Promise<DesktopState>;    // fechar a janela mantém na bandeja
  chooseDataDir(): Promise<{ changed: boolean; state: DesktopState }>;  // escolhe pasta e reinicia o backend
  setPort(port: number): Promise<DesktopState>;               // 1024–65535; reinicia o backend
  openPath(kind: "data" | "logs" | "exports" | "env"): Promise<void>;
  openExternal(url: string): Promise<void>;                   // só http/https
  pickVideoFiles(): Promise<string[]>;                        // diálogo nativo; devolve caminhos locais
  getPathForFile(file: File): string;                         // caminho de um arquivo arrastado para a janela
  restartBackend(): Promise<void>;
  installGpuPack(): Promise<{ ok: boolean; message: string }>;
  onGpuProgress(cb: (line: string) => void): () => void;
  onNavigate(cb: (path: string) => void): () => void;         // bandeja/notificação pedem uma rota
  // gravação de live (seção 11)
  listCaptureSources(): Promise<{ id: string; name: string; kind: "screen" | "window"; thumbnail: string }[]>;
  capturePreview(sourceId: string): Promise<{ image: string; width: number; height: number }>;  // até 1280×720
  startRecording(o: { sessionId: number; sourceId: string; sourceName: string; title: string;
    segmentSeconds: number; overlapSeconds: number; quality: "720p30" | "1080p30" | "1080p60";
    crop: { x: number; y: number; w: number; h: number } | null }): Promise<RecordingState>;
  stopRecording(): Promise<RecordingState>;
  markMoment(): Promise<{ t: number; n: number | null }>;      // o mesmo que F8
  getRecording(): Promise<RecordingState>;
  onRecording(cb: (state: RecordingState) => void): () => void;
}
interface DesktopState {
  packaged: boolean; dataDir: string; logsDir: string; envFile: string; port: number;
  autoStart: boolean; closeToTray: boolean;
  gpu: { installed: boolean; dir: string; installing: boolean };
}
```

Regras do preload: `contextIsolation: true`, `sandbox: true`, `nodeIntegration: false`; nada de
`ipcRenderer` exposto direto; cada método valida os argumentos no processo principal.
O preload também acrescenta a classe `is-desktop` ao `<html>` antes do primeiro quadro.

Comportamento que os dois lados assumem:

- Quando falham, os métodos rejeitam com um `Error` cuja mensagem já está em português, pronta para mostrar.
- `chooseDataDir`: o painel explica as consequências e pede a confirmação **antes** de chamar; o processo
  principal só abre o seletor de pasta, valida a escolha (gravável, não é a raiz do disco, fora da pasta de
  instalação) e reinicia o backend.
- A pasta de dados nunca fica na pasta de instalação nem dentro dela (o instalador mexe nessa pasta ao atualizar
  e ao desinstalar). Se a pasta configurada estiver lá ao iniciar o backend (o programa foi instalado por cima
  dela, por exemplo), a partida falha com o erro `data-dir` e a tela de erro oferece "Escolher outra pasta".
  Só vale no app empacotado; em desenvolvimento não há pasta de instalação.
- `chooseDataDir` e `setPort` recarregam a janela no novo endereço. `restartBackend` não recarrega: o painel
  espera `GET /api/health` responder e recarrega sozinho.
- `installGpuPack`: quando termina bem, o processo principal já reiniciou o backend; o painel só lê
  `GET /api/settings` de novo.
- `openPath("env")` mostra o `config.env` selecionado na pasta (ou abre a pasta de dados, se ele ainda não
  existe); `exports` é `<pasta de dados>\clips`.
- Se ninguém assinou `onNavigate` (tela de login, por exemplo), o preload navega direto para a rota pedida.
- Ctrl, Shift ou o botão do meio num link do painel pedem uma nova aba ou janela, que o programa não tem. O
  processo principal não recarrega a janela: emite `onNavigate` com a rota, e o painel pode perguntar antes de
  sair de uma tela com alterações não salvas. Só endereços `/api/...` continuam sendo carregados direto.

## 6. Janela e barra de título

- `titleBarStyle: "hidden"` + `titleBarOverlay` (controles nativos do Windows sobre o conteúdo), altura **40 px**.
- O painel, quando `html.is-desktop`, reserva essa faixa: usa `env(titlebar-area-height, 40px)` e deixa livre a
  largura dos botões nativos (`env(titlebar-area-width)`); a faixa é região de arrasto
  (`-webkit-app-region: drag`) e os controles dentro dela são `no-drag`.
- O processo principal mantém as cores do overlay iguais ao tema (escuro `#17181b` / claro `#eceef1`).
- A janela nunca sai do painel. Links externos e navegação para outra origem abrem na **janela interna**
  do programa (seção 10); só a autorização de contas vai para o navegador padrão.
- Pedidos de permissão (câmera, microfone, localização etc.) são sempre negados. As únicas exceções, e só
  para o próprio painel, são copiar texto para a área de transferência e vídeo em tela cheia. A captura de tela
  da gravação de live não passa pela janela do painel: fica numa janela oculta própria (seção 11).

## 7. Importação no desktop

No app, "Adicionar vídeo" usa `pickVideoFiles()` e arrastar-e-soltar com `getPathForFile()`; cada caminho é
enviado a `POST /api/videos/import` com `local_path` (o arquivo é usado onde está, sem cópia nem upload).
Sem o Electron (desenvolvimento) o upload por HTTP continua como está.

## 8. Notificações e bandeja

O processo principal consulta `GET /api/notifications?unread=true` a cada 30 s com os cookies da própria
janela e mostra um aviso nativo para cada notificação nova de nível `action` ou `warning` (mais de três de
uma vez viram um aviso só, que abre `/notificacoes`); clicar foca a janela e emite `onNavigate(link)`.
Menu da bandeja: Abrir · Pausar/retomar automação · Abrir pasta de dados ·
Iniciar com o Windows · Sair. Durante uma gravação de live, o menu começa com "● Gravando a live" (abre
`/gravar`), "Marcar momento" e "Parar gravação".

A bandeja lê e altera a automação por uma rota leve, `GET /api/automation` → `{"paused": bool}` e
`PUT /api/automation` com `{"paused": bool}` (exigem login). Ela não usa `/api/settings`, que na primeira
chamada testa NVENC, GPU e modelos de IA e pode levar mais de 10 s num programa recém-aberto. O backend
também faz esse aquecimento em segundo plano ao iniciar.

## 9. Empacotamento

`scripts\build_desktop.ps1` (raiz): compila o painel, monta `desktop\bundle\` (runtime, site-packages, ffmpeg,
app) e roda o electron-builder. Saídas em `desktop\dist\`:
`win-unpacked\Clipador.exe` (pasta pronta) e `Clipador-Setup-<versão>.exe` (instalador NSIS, por usuário, sem admin).

O instalador **não** inclui as bibliotecas CUDA (≈ 2 GB): a aceleração NVIDIA é instalada pelo próprio app
(`installGpuPack`, via `pip --target` em `CLIPADOR_GPU_DIR`). A codificação NVENC não depende delas.

Ao desinstalar e ao atualizar, o desinstalador remove só o que o instalador gravou: `resources\`, `locales\` e
os arquivos do Electron na raiz da pasta de instalação (macro `customRemoveFiles` em `desktop\build\installer.nsh`,
no lugar do `RMDir /r $INSTDIR` padrão do electron-builder). Qualquer outra pasta que exista ali continua no
lugar, e a pasta de instalação só é removida se ficar vazia.

Teste rápido das três partes juntas: `npm run smoke` em `desktop\` (ou `Clipador.exe --smoke` no app
empacotado). Sobe o backend na porta 8011 (`CLIPADOR_SMOKE_PORT` troca) com perfil e pasta de dados
temporários e confere o preload, o IPC, o ambiente que chegou ao backend, a página do OAuth, `onNavigate`,
a barra de título, a política de conteúdo e a gravação de live (grava a primeira tela por ~14 s de verdade,
com partes de 6 s; `CLIPADOR_SMOKE_SKIP_RECORDING=1` pula). Código de saída 0 = tudo certo; o relatório fica em
`%TEMP%\clipador-smoke\smoke-result.json`.

Teste longo da gravação, com o pipeline inteiro (uns 10 min): `CLIPADOR_SMOKE_LONG_RECORD=<vídeo>`,
`CLIPADOR_SMOKE_TIMEOUT_S=1800` e `CLIPADOR_SMOKE_DATA_DIR=<pasta com models\>`. O vídeo toca no `ffplay` como
se fosse a live, a janela dele é gravada com som (silenciado nos alto-falantes) em partes de 2 min, o momento é
marcado em 199 s e o teste espera cada parte e o momento virarem cortes.

## 10. Tudo dentro do programa

O usuário nunca usa o Clipador por um navegador.

**Acesso só pela janela do programa.** A cada abertura o processo principal gera um segredo aleatório, passa ao
backend em `CLIPADOR_DESKTOP_TOKEN` e o acrescenta, no cabeçalho `X-Clipador-Desktop`, a todo pedido da sessão
da janela para `localhost`/`127.0.0.1` na porta do app (`webRequest.onBeforeSendHeaders`) e às chamadas do
processo principal (bandeja e notificações). No backend, com `CLIPADOR_DESKTOP=1` e o segredo definido, o
middleware `desktop_only` responde **403** a qualquer pedido sem o cabeçalho correto: JSON com `detail` nas
rotas `/api/...` e uma página de aviso ("Abra o Clipador") nas demais. Duas rotas continuam abertas:

| Rota | Por quê |
|---|---|
| `GET /api/health` | o próprio `Clipador.exe` a consulta antes de abrir a janela |
| `GET /api/oauth/{plataforma}/callback` | o retorno da autorização chega pelo navegador padrão |

Vale só o caminho exato: qualquer variação (barras duplicadas, `..`, caracteres que o Windows não aceita em
nomes de arquivo) recebe o mesmo 403 sem o cabeçalho e 404 com ele, nunca um erro interno.

Sem o segredo definido (backend iniciado à mão, em desenvolvimento ou nos testes) nada é bloqueado.

**Janela interna para links.** Qualquer endereço `http(s)` fora do painel (vídeo de referência, post publicado,
documentação) abre numa segunda janela do programa: sessão própria e não persistente (`clipador-visualizador`),
`sandbox`, `contextIsolation`, sem preload, sem permissões e sem downloads. Ela recusa endereços desta máquina
(`localhost`, `127.*`) e esquemas que não sejam `http`/`https`, e "abrir em nova aba" continua na mesma janela.

**Única saída para o navegador padrão.** `window.clipador.openExternal(url)` só chama o navegador quando o
endereço é a tela de autorização de uma plataforma (`accounts.google.com`, `www.facebook.com`, `www.tiktok.com`);
qualquer outro endereço vai para a janela interna. Google, Meta e TikTok não permitem login dentro de janelas
embutidas, e contornar isso (por exemplo, disfarçando o identificador do navegador) violaria as políticas de
OAuth dessas plataformas e arriscaria o bloqueio do app.

## 11. Gravação de live

O programa grava a live que está passando na tela, em partes, enquanto ela acontece
(`desktop/src/recorder.js` + `backend/clipador/live.py`).

1. O painel cria a gravação no backend (`POST /api/lives` com projeto, título, tamanho das partes,
   `capture: { crop, fps }` e a confirmação de direitos) e chama `startRecording` com o número dela, a fonte
   escolhida e a mesma área (`crop`, frações da imagem; `null` = a fonte inteira).
2. O processo principal abre uma **janela oculta** (`recorder/recorder.html`) numa sessão própria
   (`clipador-gravador`, sem rede, só ela com permissão de captura). `setDisplayMediaRequestHandler` responde
   com a fonte escolhida e `audio: "loopback"` (o som do computador inteiro). A gravação não depende do
   painel: continua com a janela recarregada, fechada na bandeja ou em outra rota.
3. A página grava em H.264 + Opus num Matroska (`video/x-matroska;codecs=avc1,opus`, pela placa quando
   existe; VP9/VP8 em WebM como alternativa). A parte *i* começa em *i* × parte e para `overlap` segundos
   depois de a seguinte começar (no máximo dois gravadores ao mesmo tempo). Os pedaços de 1 s vão para o
   processo principal, que escreve `<dados>\lives\<id>\seg-NNNN.mkv`.
4. Cada parte aberta e fechada é avisada ao backend (`POST /api/lives/<id>/segments`, em ordem, com novas
   tentativas). O backend remonta a parte fechada sem recodificar (`parte-NNNN.mkv`, ganha duração e índice),
   cria o vídeo e o põe no pipeline. Cada parte só fica com os cortes cujo centro cai na "parte dela".
   **Área da live**: com `crop`, a captura é maior (para o retângulo ficar perto da qualidade pedida, até 4K) e
   com mais bits; o backend recorta ao fechar a parte (filtro `crop` + `fps` constante, NVENC quando há) e o
   recorte de cada momento marcado tira o mesmo retângulo da parte ainda aberta. O recorte não é feito no
   gravador: uma faixa gerada (`MediaStreamTrackGenerator`) junto com o som faz o `MediaRecorder` do Chromium
   segurar áudio e vídeo por ~7 s a cada parte nova (medido no Electron 45).
5. **F8** (atalho global, só durante a gravação), o botão do painel ou a bandeja chamam `markMoment`: o
   instante vai para `POST /api/lives/<id>/marks` e, 25 s depois, o backend recorta 1 min antes e 20 s depois
   da parte que contém o lance (mesmo ainda aberta) e faz o corte desse momento.
6. Parar: as partes em gravação são fechadas; se a mais nova tiver menos de 15 s e a anterior cobrir o mesmo
   tempo, ela é descartada (`state: "discarded"`) e a anterior vira a última. `POST /api/lives/<id>/stop`.
   Sair do programa durante a gravação para a gravação antes. O disco é conferido a cada 20 s (para abaixo de
   2 GB livres).
7. Se o programa cair, a próxima partida do backend marca a gravação como interrompida e fecha as partes que
   ficaram abertas: o Matroska é legível até onde chegou, então o que foi gravado também vira cortes.

`RecordingState`: `{ status: "idle" | "starting" | "recording" | "stopping", shortcut, sessionId, title,
sourceName, quality, elapsed, bytes, segments, marks, audio, width, height, fps, warning, error, last }`;
`last` resume a gravação anterior depois de parar. O estado chega pelo canal `clipador:recording` como JSON.

Limites: o som é o do computador inteiro (não só da janela); uma janela minimizada não é capturada; gravar uma
janela inclui a barra de título dela (e, num navegador, abas e endereço): por isso a área da live. Sem área, a
imagem tem taxa de quadros variável (a tela parada quase não gera quadros), e a análise e o render forçam uma
taxa constante com o filtro `fps`.
