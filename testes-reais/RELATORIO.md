# Relatório: cortes de lives reais (teste do Clipador)

Data: 17/11/2026. Tudo rodou nesta máquina, como programa de Windows, sem navegador. Não baixei vídeo de nenhuma plataforma: a live foi capturada da tela pelo "Gravar live" do Clipador. Usei uma pasta de dados de teste, sem mexer na pasta real (`C:\Clipador\data`) nem na do Clipador instalado.

## Resumo

- **Lives gravadas:** só uma, do **cellbit na Twitch** (cerca de 25 min). O YouTube (Inteligência Ltda.) **não foi gravado**; o motivo está abaixo.
- **Cortes antes das correções:** 10 renderizados, nenhum publicável. Um era todo preto, e os outros 9 saíram mudos e com a parte de cima mostrando queixo, microfone ou parede.
- **Cortes depois das correções:** a seleção refeita do zero deu **12 cortes válidos**, mais 2 substituídos por cortes que pegam o lance inteiro. **O motor recusou os 12 no render**, porque a gravação está sem som. É o comportamento certo: corte mudo não é corte.
- **Para conferir a imagem**, liberei esses 12 sem som e renderizei. Estão em `C:\Clipador\testes-reais\twitch-cellbit\depois\`. **Continuam impublicáveis**, porque não têm som.
- **Testes:** pytest com **481 passed**, build do painel ok, `npm run smoke` com exit 0, instalador gerado e smoke do programa empacotado com **exit 0**.

## 1. A gravação

| | |
|---|---|
| Live | cellbit, Twitch: "REVELANDO - A VIGÍLIA, Ordem Paranormal RPG", um programa de estúdio com mesa e várias câmeras |
| Duração | 1499 s (cerca de 25 min), 240 MB, 1280x720 |
| Chat | 2637 mensagens; 8 sugestões de corte, 3 aceitas |
| Marcas F8 | 4, programadas pelo teste em 250, 640, 1010 e 1340 s (ninguém apertou a tecla) |

**Por que não o Gaules:** na hora ele estava em reprise, com o chat parado. Usei o cellbit, que estava ao vivo.

**O defeito que estragou a gravação:** uns 20 s depois do início, a janela da live foi minimizada e o `electron.exe` dos testes ficou **mudo no Mixer de volume do Windows**. Não foi o Clipador nem o teste que fez isso. O Windows guardou esse mudo para o executável. Resultado:

- áudio zerado (-91 dB) dos ~20 s até o fim;
- imagem preta até uns 150 s.

**YouTube não gravado:** com o mudo guardado no Mixer, uma gravação nova provavelmente sairia muda também, e eu não mexo no Mixer de quem usa o PC. Para gravar:

1. Tire o mudo do "electron" no Mixer de volume do Windows.
2. Deixe a janela da live aberta, sem minimizar.
3. Rode `bash C:\Users\lcas0\AppData\Local\Temp\claude\f6f71acbc66d8aa1\7fe1869f-dc08-48f8-a899-9da64eba89a5\scratchpad\reais\run-live.sh youtube`.

## 2. O que foi reprocessado

O reprocessamento foi do zero, na pasta de teste `...\scratchpad\reais\data`, em três passos:

1. **Limpeza:** apaguei todos os cortes, tarefas, avisos e `chat.json`. Antes guardei uma cópia em `...\scratchpad\fechar\backup`.
2. **Transcrição e análise:** refiz a transcrição dos 12 vídeos e depois a análise forçada (som, imagem, câmera e jogo).
3. **Seleção e render:** refiz os dois na ordem da live, pelo motor (sem Electron), com a IA local (Ollama) ligada como na gravação. O modelo de fala entrou pela junção `models`, sem ser baixado de novo.

**Resultado de cada vídeo** (`depois\resumo-resultado-do-motor.json`):

- **Parte 1 (0 a 34 s):** 0 cortes. O motor descartou o trecho preto e avisou "Trecho sem imagem: 25 s de tela preta… Confira a captura (janela minimizada ou fonte errada)". Antes ele tinha virado o corte 1, todo preto.
- **Vídeos 2 a 11:** a câmera do streamer agora é `talking_head`, ou seja, programa de câmeras, sem webcam. Antes ela era detectada errado em quase todos.
- **Som:** todos os cortes saíram marcados `sem_som`, com o aviso "A gravação está sem som". No render, cada um parou com a mensagem "Gravação sem som neste trecho (-55 a -70 LUFS): o corte não foi gerado. Confira se o programa da live não estava mudo no Mixer de volume do Windows".
- **Idioma:** ficou `pt` em todos. Antes era `en` com 0,52 de confiança, detectado em cima do silêncio.

### Correções que fiz nesta rodada

1. **Cortes sobrepostos.** Um corte que falha no render não contava como "corte já feito", e as partes seguintes recortavam o mesmo lance de novo. Na primeira tentativa saíram "Acabou o mel" duas vezes, com 17 s em comum, e o "dano de assombração" partido. Agora o corte que falhou continua ocupando o lance e pode ser substituído pelo lance inteiro.
   - Arquivo: `backend\clipador\pipeline.py` (`_live_cuts`).
   - Teste novo: `test_failed_cut_of_another_live_video_still_holds_its_moment`.
2. **Escolha da capa.** A função feita pela outra frente (rosto inteiro e nítido, fora de fusão e de troca de câmera) agora está ligada ao produto em `backend\clipador\editing.py`.
   - Se o usuário mudar o trecho e a capa ainda couber nele, ela fica onde estava. Isso respeita a capa escolhida à mão.
3. **Layout ao voltar para o automático.** Ao "voltar ao automático" o layout, o plano de quadro inteiro (`full_frame`) agora também é recalculado, nos planos abertos.
   - Arquivo: `backend\clipador\api\library.py`.

## 3. Antes e depois

**Notas de 0 a 10.** As de "antes" são a média das três avaliações anteriores. As de "depois" são minhas, olhando 7 quadros de cada corte (folhas em `...\scratchpad\fechar\quadros-depois\`), as capas e os textos.

| Critério | Antes (10 cortes) | Depois (12 cortes) |
|---|---|---|
| Escolha do momento e bordas | 3,8 | 4,8 |
| Visual (layout, enquadramento, capa) | 2,2 | 5,4 |
| Texto (título, descrição, hashtags, gancho) | 0,9 | 3,3 |
| Publicável hoje | 0 de 10 | 0 de 12 (sem som) |

### O que melhorou, com prova nos quadros

- **Visual.** A parte de cima já não mostra queixo, bigode ou parede ampliados 7,8 vezes. Nos closes, o recorte vertical segue o rosto. Nos planos abertos, o quadro inteiro aparece com fundo desfocado, sem cortar ninguém da mesa.
  - Comparação: `reais\frames\sheet_c002.jpg` (antes) contra `fechar\quadros-depois\sheet_corte-040.jpg` (depois), e `sheet_c008.jpg` contra `sheet_corte-048.jpg`.
- **Capas.** Nenhuma ficou preta, em queixo, em parede ou no meio de uma fusão; 8 das 12 são rostos.
  - Comparação: `reais\frames\capas_1a10.jpg` contra `fechar\capas-depois.jpg`.
- **O melhor lance da live (dano de assombração)** agora é um corte só, de 3:53 a 4:44: tem a causa, a revelação, as risadas e a reação. Antes ele saía partido em dois cortes, e a sugestão mais forte do chat não virava corte.
- **Picos que antes ficavam de fora agora viram corte:**
  - A BOTA, junto com o "acabou o mel";
  - CANONIZOU ("Deve ter");
  - ZIKOU;
  - BAD ENDING, que agora vai até as risadas;
  - a revelação das artes.
- **Marcas F8 sem lance** (10:40 e 16:50) saem com nota 15 e o aviso "Nenhum lance detectado… confira antes de publicar". Antes passavam como "Jogada impressionante".
- **Texto.**
  - Não há mais títulos em inglês, nem jogo inventado (Zelda, #cellbitgame) nem jargão ("pulsos de áudio e movimento", "visual peak").
  - O motivo usa o minuto da live.
  - O assunto vem do chat (dano de assombração, acabou o mel, zikou, bed ending).
  - O título do YouTube sai em CAIXA ALTA com o nome do streamer, e os créditos dizem "canal de cortes não oficial".

## 4. Os melhores cortes

Todos estão em `C:\Clipador\testes-reais\twitch-cellbit\depois\`. **Estão mudos**: foram liberados sem som só para conferir a imagem.

| Corte | Trecho na live | Conteúdo |
|---|---|---|
| `corte-040.mp4` | 3:53–4:44 | "CELLBIT SOFREU DANO DE ASSOMBRAÇÃO NA LIVE": o lance inteiro com a reação |
| `corte-048.mp4` | 13:16–14:00 | "E do nada": maior pico da parte 3, com preparação e reação |
| `corte-049.mp4` | 14:42–15:23 | "Zikou": risada do chat no meio do corte |
| `corte-042.mp4` | 5:23–6:22 | "Acabou o mel" e "A bota" juntos. São 59 s, no limite, e quase só plano aberto |
| `corte-050.mp4` | 21:31–22:25 | "Que lindo": reação à revelação das artes |

## 5. Problemas que continuam

1. **Nenhum corte é publicável.** A gravação ficou muda por causa do mudo no Mixer. O Clipador avisa disso depois de cada parte e recusa o render, mas **não avisa durante a gravação** que o som zerou. O ideal seria um alerta ao vivo: "a captura está sem som há 30 s".
2. **Legenda, gancho falado e sincronia não foram testados em vídeo real.** Sem fala não há legenda; o gancho saiu do chat. As correções de legenda (frases, sem palavra solta piscando) só foram provadas nos testes e no corte 1, que é preto.
3. **Plano aberto em tela vertical fica pequeno.** O quadro inteiro ocupa só uma faixa de ~30% da altura, e o resto é desfoque. Isso aparece mais nos cortes "Bed ending" (55 s quase só no plano aberto) e na revelação das artes, onde os desenhos ficam minúsculos. Não corta ninguém, mas prende pouco a atenção.
4. **Textos da IA local (llama3.2) ainda erram.**
   - Hashtag quebrada: `#cortesdo`.
   - Gênero trocado: "A reação da Cellbit".
   - Nome partido: "POEMA NA YU ZURI", em vez de Nayu.
   - Coisa inventada:
     - "enquanto Cellbit jogava" (não havia jogo);
     - "BRIGA NA CENA FINAL DO JOGO", no corte sem lance;
     - "A tela ficou toda vermelha", que não confirmei nos quadros.
   - Os títulos de trabalho seguem fracos ("Reação", "Deve ter", "História ou acontecimento inesperado").
5. **Capas com a mão no rosto.** Várias capas pegam o rosto com a mão na frente ou de olhos fechados, porque o detector não percebe isso.
6. **Ainda faltam peças no painel e na publicação.**
   - O painel não mostra o aviso de corte sem som ou com imagem preta, nem tem um botão para liberar o corte.
   - A liberação de imagem preta (`allow_black`) não pode ser editada pela API.
   - `publish/base.py` não remove hashtags repetidas que só diferem no acento.
   - Não há revisão ortográfica em português.
7. **Ainda não foi testado:** som de outros programas vazando para o corte, bipe de palavrão e tempo do lance até o corte pronto (o reprocesso não é ao vivo).
8. **Captura lenta no começo.** No início a captura rodou a 17 qps, com aviso de que o processador não dava conta; depois estabilizou em 30 qps, com codificação por software.

## 6. Testes

| Comando | Resultado |
|---|---|
| `cd C:\Clipador\backend ; .\.venv\Scripts\python.exe -m pytest -q` | **481 passed** (4 min 47 s) |
| `cd C:\Clipador\frontend ; npm run build` | exit 0 (só o aviso de pacote acima de 500 kB) |
| `cd C:\Clipador\desktop ; npm run smoke` | exit 0, `[smoke] OK` |
| `powershell -ExecutionPolicy Bypass -File C:\Clipador\scripts\build_desktop.ps1` | exit 0. Gerou `C:\Clipador\desktop\dist\Clipador-Setup-0.1.0.exe` (342 MB), sem assinatura digital |
| `C:\Clipador\desktop\dist\win-unpacked\Clipador.exe --smoke` | **exit 0**, `"ok": true` |

## Arquivos

- **Antes:** `C:\Clipador\testes-reais\twitch-cellbit\corte-001.mp4` a `corte-010.mp4`, com `cortes.json` e `resumo.json`.
- **Depois:** `C:\Clipador\testes-reais\twitch-cellbit\depois\`, com:
  - `corte-040.mp4` a `corte-052.mp4` e as capas `capa-*.jpg`;
  - `cortes.json`: os cortes liberados sem som, com medida de volume e de imagem preta;
  - `cortes-resultado-do-motor.json` e `resumo-resultado-do-motor.json`: o resultado real do motor, com as recusas por falta de som.
- **Scripts do reprocesso:** `C:\Users\lcas0\AppData\Local\Temp\claude\f6f71acbc66d8aa1\7fe1869f-dc08-48f8-a899-9da64eba89a5\scratchpad\fechar\`
  - `reset.py`, `drive.py`, `forcar_render.py`, `exportar_depois.py` e `folhas.sh`;
  - logs de build, smoke e pytest.
- **Código alterado nesta rodada:**
  - `backend\clipador\pipeline.py`
  - `backend\clipador\editing.py`
  - `backend\clipador\api\library.py`
  - `backend\tests\test_cortes_lives_reais.py`


---

# Gravar pelo link (segundo plano, sem som no PC)

Data: 18/11/2026, entre 00h11 e 00h52. Tudo rodou como programa de Windows (Electron do Clipador), sem navegador e sem baixar vídeo das plataformas: o Clipador abriu a live num player escondido dele mesmo, como um espectador, e gravou o que tocava. A pasta de dados foi uma pasta de teste nova (`...\scratchpad\link\data`, modelo de fala ligado por junction). O "electron" **continuou mudo no Mixer de volume do Windows** o tempo todo, e eu não mexi nisso.

## Resumo

- **O pedido funciona:** nas duas lives, a janela do painel ficou **oculta o tempo todo**, a janela do player **nunca apareceu**, e **nenhum som saiu no PC**. Mesmo assim, as partes e os cortes saíram **com imagem e som de verdade**.
- **Twitch (felps, ao vivo, "noitinha :)", Just Chatting):**
  - 10 min de gravação, chat ligado sozinho pelo link: 711 mensagens e 1 sugestão;
  - 2 marcas F8;
  - 4 cortes renderizados. Um deles foi substituído pelo próprio motor por um corte que pega o lance inteiro, então ficam 3 cortes válidos.
- **YouTube (CNN Brasil, `youtube.com/@CNNbrasil/live`, "CNN MADRUGADA"):** 8 min de gravação, 2 marcas F8 e 4 cortes renderizados. O Inteligência Ltda. não estava ao vivo na hora: a página não tinha `"isLiveNow":true`.
- **Testes:**

  | Teste | Resultado |
  |---|---|
  | pytest | **538 passed** |
  | Build do painel | ok |
  | `npm run smoke` normal | exit 0 |
  | Instalador | gerado |
  | Smoke do `Clipador.exe` empacotado | **exit 0** |

## Prova de que nada tocou no PC

| Medida | Twitch | YouTube |
|---|---|---|
| Página do player audível (Chromium `isCurrentlyAudible`), amostras a cada 2 s | **0 de 298** | **0 de 239** |
| Janela do player visível / painel visível | nunca / nunca | nunca / nunca |
| Sessões de som do Windows (medidor de pico por programa, 20 s, leitura sem mudar nada) | nenhuma sessão do Electron. Discord e Edge com pico 0,17, o que mostra que o medidor funcionava | nenhuma sessão do Electron. Discord e Edge com pico 0,11 |
| Som que chegou à gravação (medido no gravador) | acima de −50 dBFS em 284 de 298 amostras, mediana −25,5 dBFS | 238 de 239, mediana −24,4 dBFS |

As planilhas do medidor estão em `som-do-windows-por-programa.csv` em cada pasta.

## Imagem, som e velocidade

| | Twitch felps | YouTube CNN Brasil |
|---|---|---|
| Começou a gravar depois do pedido | 5,3 s | 18,8 s (anúncio no começo, pulado pelo botão "Pular" com clique de verdade) |
| Player | 1920x1080, a live a 60 qps | 1920x1080, a 30 qps |
| Partes gravadas | h264 1920x1080 a 29,9 qps, opus estéreo | h264 1920x1080 a 29,6 qps, opus estéreo |
| Partes: EBU R128 (integrado, pico real) | parte 0: −19,6 LUFS, −1,2 dBFS (390 s); parte 1: −19,0 LUFS, −2,0 dBFS (301 s) | parte 0: −20,9 LUFS, −0,9 dBFS (330 s); parte 1: −21,6 LUFS, −0,9 dBFS (241 s) |
| Tela preta (blackdetect) | 0 s | 0 s |
| Estados do player | só "tocando" | só "tocando" depois do anúncio |
| Avisos de saúde | nenhum | nenhum |
| CPU e memória do Electron inteiro (medianas) | 0,69 núcleo, 500 MB | 0,76 núcleo, 926 MB |
| Do F8 ao corte pronto | 102 s e 62 s | 81 s e 70 s |

## Cortes (EBU R128 com ffmpeg `ebur128` em cada arquivo final)

Todos os cortes saíram em h264 1080x1920 a 30 qps, com aac estéreo, 0 s de tela preta e nenhum perto de −70 LUFS.

| Corte | Trecho da live | Título (sem IA) | Gancho | LUFS | Pico real |
|---|---|---|---|---|---|
| Twitch 001 (F8) | 2:53–3:34 | Tanto é que o nome disso é efeito Streisand | "Tanto é que o nome disso é…" | −14,0 | −1,0 |
| Twitch 002 (parte 0) | 0:00–0:15 | Mas amanhã é o da Nova Zelândia, né?. É a versão | (nenhum) | −14,0 | −1,2 |
| Twitch 003 (F8) | 6:12–6:32 | Não, não dá, mano. Dá pra voltar no tempo | "Dá pra voltar no tempo" | −14,3 | −1,2 |
| Twitch 004 (parte 1) | 5:54–6:35 | Não, não dá, mano. Dá pra voltar no tempo | "Não é isso o nome da linha?" | −14,3 | −1,2 |
| YouTube 005 (F8) | 2:00–2:50 | Eu sempre uso duas palavras para definir isso | "Eu sempre uso duas palavras…" | −13,8 | −1,2 |
| YouTube 006 (parte 0) | 2:51–3:25 | E vamos, então, entender o que é esse melhor e construir isso juntos, entendendo | (nenhum) | −13,8 | −1,2 |
| YouTube 007 (F8) | 5:14–5:44 | Isso faz com que a gente valorize pouco a educação | (nenhum) | −13,5 | −1,3 |
| YouTube 008 (parte 1) | 7:46–8:01 | Vamos tirar só uma foto aqui, todos nós aqui? | "Muito obrigado, Paulo" | −14,2 | −1,1 |

O corte 003 foi rejeitado pelo próprio motor (`substituido_por: 4`), porque o 004 pega o lance inteiro: a explicação da linha internacional de data e a reação.

**Legenda e gancho saem da fala.** Extraí um quadro no meio de cada fala do `.srt` e olhei as folhas de quadros (`quadros\folha_corte-NNN.jpg`, com o texto esperado em `quadros\corte-NNN.txt`). Em todas, a legenda queimada é a fala daquele instante. Exemplos:

- **Twitch:** "fotógrafo", "uma das mansões era dela", "que ninguém soubesse que a mansão", "Dá pra voltar no tempo Cadê?" e "Não é isso o nome da linha?".
- **YouTube:** "A gente precisa desnaturalizar", "porque muitas vezes a gente não", "um resultado educacional pífio" e "Eu sempre uso duas palavras".

Os ganchos são frases ditas no próprio trecho. Não aparece botão do player, barra de progresso nem ponteiro do mouse em nenhum quadro, nem nas prévias (`previa-do-player.jpg`). A faixa de notícias da CNN e o chat sobreposto do felps são da própria transmissão.

## Melhores cortes

1. `C:\Clipador\testes-reais\link-twitch-felps\corte-004.mp4`: a confusão com a linha internacional de data, do começo até a reação. 40 s, −14,3 LUFS.
2. `C:\Clipador\testes-reais\link-twitch-felps\corte-001.mp4`: o felps explica o efeito Streisand. 40 s, −14,0 LUFS.
3. `C:\Clipador\testes-reais\link-youtube-cnnbrasil\corte-007.mp4`: "A gente precisa desnaturalizar o fracasso escolar". 30 s, −13,5 LUFS.

## Correções feitas nesta rodada

- **Motor, render de cortes longos (`backend\clipador\media\render.py` e `timeline.py`):** cortes de uns 50 s ou mais com layout que segue o rosto falhavam com "FFmpeg −22 Invalid argument". Isso já tinha acontecido em 2 cortes do teste anterior do YouTube pelo link.
  - **Causa:** o FFmpeg 8.1 recusa uma soma com mais de 96 parcelas seguidas, e a expressão do enquadramento tinha uma parcela a cada 0,5 s.
  - **Correção:** a soma agora vai agrupada entre parênteses (`sum_expr`). Isso vale também para as janelas de tela cheia, os bipes, o zoom e o `select`.
  - **Conferência:** os dois cortes que falhavam renderizam agora (49,5 s e 59 s).
  - **Testes novos:** `backend\tests\test_expressoes_ffmpeg.py`.
  - **Atenção:** a gravação da Twitch rodou com o motor antigo, iniciado antes da correção. Nenhum corte dela era longo o bastante para falhar. A do YouTube já rodou com a correção.
- **Motor, títulos sem IA (`backend\clipador\ai\selection.py`):** duas frases juntadas viravam "né?. É a versão". Agora fica "né? É a versão", com teste. O corte 002 acima foi gerado antes da correção.
- **Painel (`frontend\src\pages\Recording.tsx`):** com o chat ligado, a dica embaixo do botão dizia "Desligado, a live é gravada sem ler o chat". Agora diz "Se desligar, a live é gravada sem ler o chat".
- **Smoke normal (`desktop\src\smoke.js`):**
  - **O problema:** falhava neste PC esperando o aviso "Sem som" sumir. O som do padrão de teste só chega à gravação pelo som do computador, e o "electron" está mudo no Mixer.
  - **A correção:** agora isso fica registrado como "NÃO verificado" (−100 dB) e o teste segue, como já acontecia no caso de outro programa tocando som.
  - **O que continua sendo exigido:** o aviso de imagem parada sumir.

**Contrato:** conferi que desktop, motor e painel falam o mesmo contrato.

- Os links normalizados pelo motor são aceitos pelo desktop sem mudança: `twitch.tv/canal`, `watch?v=`, `@canal/live`, `channel/UC…/live` e `kick.com/canal`.
- O painel manda `source_kind`/`source_url` ao motor e abre no desktop o `capture.url` devolvido.
- O estado `player` e o `sourceKind: "link"` batem com os tipos do painel.

Nas capturas do painel dentro do Electron (`C:\Clipador\testes-reais\link-painel\`):

- os dois modos aparecem, com "Link da live" marcado como recomendado;
- o link é detectado ("Twitch · canal felps" e "YouTube · a live que estiver no ar no canal @CNNbrasil");
- o chat é preenchido pelo link;
- um link de vídeo gravado mostra o erro em vermelho;
- as gravações anteriores aparecem como "Twitch · felps" e "YouTube · @CNNbrasil".

## O que não funcionou ou não foi testado

- **Qualidade dos textos sem IA:**
  - O corte 002 tem título ruim e começa no meio de uma frase ("hora?").
  - O corte 007 da CNN recebeu o tipo "engraçado" e 😂 no título do YouTube, mas é uma fala séria.
  - O layout do 007 (`facecam_split`) pôs um zoom do rosto da mesma pessoa em cima: a "câmera" detectada era a própria entrevistada.
  - Não há chave de IA nem Ollama neste PC: todos os títulos são heurísticos.
- **Fim da live de verdade:** não testado. Nenhuma das duas acabou durante o teste. O desktop testou antes só por simulação.
- **Anúncio no meio da live:**
  - Na Twitch não apareceu nenhum, e o `ads.jsonl` ficou vazio.
  - No YouTube só houve o anúncio do começo, antes de a gravação começar.
- **Gravação longa (horas), raid da Twitch e "ainda está assistindo?":** não testados.
- **Kick:** fora desta rodada. O desktop testou antes em 1280x720.

## Arquivos

- **Twitch:** `C:\Clipador\testes-reais\link-twitch-felps\`
  - cortes: `corte-001.mp4` a `corte-004.mp4`, com `.srt`, capas, `cortes.json` (título, gancho, legenda, nível de áudio, fala transcrita) e `resumo.json` (sessão, partes com LUFS, marcas, chat);
  - verificação: `quadros\`, `relatorio-gravacao.json` (amostras a cada 2 s), `smoke.log`, `previa-do-player.jpg` e `som-do-windows-por-programa.csv`.
- **YouTube:** `C:\Clipador\testes-reais\link-youtube-cnnbrasil\`, com `corte-005.mp4` a `corte-008.mp4` e os mesmos arquivos.
- **Scripts:** `C:\Users\lcas0\AppData\Local\Temp\claude\f6f71acbc66d8aa1\7fe1869f-dc08-48f8-a899-9da64eba89a5\scratchpad\link\`
  - `run-link.sh`, `exportar_link.py`, `folha_srt.py`, `picos.ps1` e `run-telas.sh`;
  - logs: `real-twitch.log`, `real-youtube.log`, `build2.log`, `pytest-final.log` e `smoke-normal-final.log`.

| Comando | Resultado |
|---|---|
| `cd C:\Clipador\backend ; .\.venv\Scripts\python.exe -m pytest -q` | **538 passed** (6 min 43 s; 534 antes + 4 novos) |
| `cd C:\Clipador\frontend ; npm run build` | exit 0 (só o aviso de pacote acima de 500 kB) |
| `cd C:\Clipador\desktop ; npm run smoke` | exit 0, `[smoke] OK`. Inclui a linha "IPC do modo link…" e a nota "sem som sumir NÃO verificado" |
| `CLIPADOR_SMOKE_LINK_URL=https://www.twitch.tv/felps` (600 s, marcas 200 e 430) | exit 0, `[smoke] OK` |
| `CLIPADOR_SMOKE_LINK_URL=https://www.youtube.com/@CNNbrasil/live` (480 s, marcas 150 e 360) | exit 0, `[smoke] OK` |
| `powershell -ExecutionPolicy Bypass -File C:\Clipador\scripts\build_desktop.ps1` | exit 0. Gerou `C:\Clipador\desktop\dist\Clipador-Setup-0.1.0.exe` (342 MB), sem assinatura |
| `C:\Clipador\desktop\dist\win-unpacked\Clipador.exe --smoke` | **exit 0**, `"ok": true` (42 linhas) |

---

# Com o Claude

Data: 18/11/2026. Mesmas duas lives gravadas pelo link (felps na Twitch, cerca de 10 min; CNN Brasil no YouTube, cerca de 8 min), reprocessadas numa **cópia** da pasta de dados de teste, com o motor apontado só para o `config.env` do Clipador instalado (`CLIPADOR_ENV_FILE`). Modelo `claude-opus-5-5`, pensamento adaptativo ligado, sem mudar o padrão. Nenhuma chamada falhou.

Três versões comparadas:

- **sem IA:** `link-twitch-felps\` e `link-youtube-cnnbrasil\` (seleção e textos só por sinais e regras);
- **claude:** `...\claude\` (primeira rodada com o Claude, antes da afinação);
- **claude-v2:** `...\claude-v2\` (código afinado: prompts sem "games", motivo que não muda de trecho, revisão dos cortes dos sinais pelo Claude, nome de exibição do canal, hashtags, legendas). Feito **pelas rotas novas do painel**: para cada vídeo, `GET /api/videos/{id}/ai-redo` (estimativa) e `POST /api/videos/{id}/ai-redo` (substitui os cortes automáticos pendentes), na ordem da gravação.

## Notas por corte (0 a 10)

Olhei 5 quadros de cada corte, as legendas (`.srt`) e os textos. Não ouvi o áudio.

| Lance | sem IA | claude | claude-v2 | O que mudou na v2 |
|---|---|---|---|---|
| felps: efeito Streisand | 3,5 (corte 1) | 6,5 (10) | **6** (9) | Termina certo ("Esse é o efeito Streisand, entendeu?"), mas começa em "Só que nessa ficou público" e perde quem é "ela". Layout `wide`. |
| felps: linha internacional de data | 5 (4) | 7,5 (12) | **8** (12) | Agora começa em "O tempo no mundo é doido" e termina em "É idiota." (5:58 a 6:55). Gancho em pergunta, sem entregar a resposta. |
| felps: plano contra o Alan | não existia | não existia | **3,5** (10) | Corte novo de 18 s sem contexto. O motivo do próprio Claude diz que falta o contexto, e a revisão não o vetou. |
| felps: Nova Zelândia (15 s) | 2 (2) | eliminado | eliminado | — |
| CNN: respeito e confiança | 3 (5) | 3,5 (13) | **4,5** (13) | Título com citação exata ("A CONFIANÇA LEVA TEMPO") e gancho de curiosidade. Continua terminando em "complicar ela ainda". |
| CNN: pais na escola no Japão | — | — | **4** (14) | Corte dos sinais de 16,5 s: só a pergunta, sem a resposta. |
| CNN: desnaturalizar o fracasso escolar | 3 (7) | 5 (15) | **6,5** (15) | Começa em "A gente precisa desnaturalizar o fracasso escolar" e termina numa frase inteira. Título com a fala exata, sem "CONVIDADO". O `facecam_split` ainda amplia um rosto borrado. |
| CNN: escola e família sem culpa | — | — | **6,5** (16) | Corte novo de 55 s com o argumento completo até "um movimento de país". |
| CNN: construir juntos / educação | 2 (6) | 3 (14) | saiu | — |
| CNN: fim de painel e foto | 1,5 (8) | 2 (16) | **saiu** | A revisão dos cortes dos sinais pelo Claude tirou. |
| **Média dos cortes para revisar** | felps 3,5 / CNN 2,4 | felps 7,0 / CNN 3,4 | **felps 5,8 / CNN 5,4** | A média do felps caiu por causa do corte fraco do Alan. Os dois lances fortes ficaram em 6 e 8. |

## Títulos e ganchos (exemplos reais)

| Corte | Título do YouTube | Gancho na tela | Capa |
|---|---|---|---|
| felps 12 | FELPS DESCOBRE A LINHA INTERNACIONAL DE DATA E NÃO ACEITA A REGRA 😂 | Cruzar o oceano e pular 1 dia? | ELE NÃO ACEITOU ISSO |
| felps 9 | FELPS EXPLICA O EFEITO STREISAND E A HISTÓRIA DA MANSÃO 😂 | Ela tentou esconder a própria mansão | O TIRO SAIU PELA CULATRA |
| CNN 15 | “DESNATURALIZAR O FRACASSO ESCOLAR”: O ALERTA SOBRE PAIS QUE DESISTEM | Por que o Brasil aceita ensino ruim? | PAIS DESISTEM DOS FILHOS |
| CNN 16 | “TEM QUE DEIXAR DE SER UM DIÁLOGO DE CULPABILIZAÇÃO”: O RECADO PARA ESCOLA E FAMÍLIA | Escola e família: o erro de sempre | CHEGA DE CULPAR |
| CNN 13 | 'A CONFIANÇA LEVA TEMPO': AS PALAVRAS QUE GUIAM O DIÁLOGO 🤝 | As 2 palavras que guiam essa relação | CONFIANÇA LEVA TEMPO |

Comparado com a versão claude:

- **Nome do canal:** não sai mais "CNNBRASIL:" no título, os créditos dizem "CNN Brasil" e as hashtags vêm em minúsculas (#cnnbrasil).
- **Gênero:** nenhum texto marca o gênero de quem fala.
- **Hashtags e legendas:** sem #reacao, #fail ou "cortesdolive", e sem "i\*\*\*\*a".
- **Títulos citados:** todos os títulos entre aspas citam a fala exata, conferido na transcrição.

## Custo real

Valores de `usage_events` (o motor registra cada chamada), conferidos com `llm.month_spend_usd()` na cópia: **US$ 0,4789 em 22 chamadas**, com 69.538 tokens de entrada e 10.039 de saída.

| | felps | CNN | Total |
|---|---|---|---|
| Custo | US$ 0,2345 | US$ 0,2444 | **US$ 0,4789** |
| Minutos de live | 10,0 | 8,0 | 18,0 |
| **Custo por hora de live** | US$ 1,40 | US$ 1,83 | **US$ 1,59** |
| Cortes que ficam para revisar | 3 | 4 | 7 |
| **Custo por corte que fica** | US$ 0,078 | US$ 0,061 | **US$ 0,068** |

Custo de cada corte (textos dele mais a seleção do vídeo dividida pelos cortes do vídeo): felps 9: US$ 0,036, 10: 0,081, 12: 0,050; CNN 13: 0,053, 14: 0,081, 15: 0,043, 16: 0,067. O corte 11, substituído pelo 12, gastou US$ 0,040 sem ficar.

Por chamada: seleção de US$ 0,016 a 0,049; revisão dos cortes dos sinais de US$ 0,009 a 0,013; título e gancho cerca de US$ 0,010; textos por plataforma cerca de US$ 0,020.

O custo por hora inclui a reanálise dos vídeos dos momentos marcados, que repetem 80 s da live.

**Tempo:** a seleção levou de 6,9 a 19,7 s por vídeo com o Claude, contra 1,0 a 4,4 s sem IA. O render com os textos levou de 8,6 a 20,0 s por corte, contra 3,0 a 12,1 s. O "Refazer com IA" completo, com seleção, textos e render, levou de 21 a 33 s por vídeo.

**Estimativa do painel contra o custo real** (depois da correção abaixo): estimado de US$ 0,071 a 0,101 por vídeo e gasto real de US$ 0,036 a 0,081. Antes da correção, a estimativa de um vídeo de momento marcado era de US$ 0,15, contra US$ 0,035 de custo real.

## Gasto total desta rodada

| Etapa | Custo |
|---|---|
| Teste da chave | US$ 0,0018 |
| Reprocessamento "claude" | US$ 0,3875 |
| Afinação dos textos | US$ 0,137 |
| Teste das rotas do painel | US$ 0,22 |
| claude-v2, 1ª tentativa (descartada, veja abaixo) | US$ 0,4662 |
| **claude-v2 final** | **US$ 0,4789** |
| **Total** | **cerca de US$ 1,69** (limite: US$ 3) |

## Integração e correções feitas nesta etapa

- **Rotas do painel contra o código afinado:** os tipos de `frontend/src/api.ts` batem com as respostas de `backend/clipador/api/ia.py`. O "Refazer com IA" chama `_fill_missing_text`, que continua compatível, e `generate_metadata` recebe os mesmos parâmetros do render. As 8 seleções desta rodada passaram por essas rotas.
- **`api/ia.py`:**
  - **Estimativa de vídeo de momento marcado:** contava 3 cortes, mas a seleção faz 1. Agora conta 1 corte. Nas partes, o máximo passou a ser 1 corte a cada 5 min.
  - **Rótulo da revisão:** passou a ser "Revisão dos cortes achados só pelos sinais", que é o que a chamada `avaliar_cortes` faz.
- **`pipeline.py`:** um corte trocado automaticamente por outro (`substituido_por`) bloqueava o trecho dele como se o usuário o tivesse recusado. Na 1ª tentativa, o "Refazer com IA" da parte 2 do felps não conseguiu trocar o corte do momento marcado, que começava em "pra outro dia.". Com a correção, a parte refez o lance inteiro (corte 12).
- **`ai/selection.py`:**
  - **Fim do corte antigo:** a janela da IA, presa aos 59 s, substituía um corte antigo mas perdia o fim dele, onde o lance fecha. Na 1ª tentativa, o corte 10 terminou em "Isso faz tempo, tá?", sem a definição do efeito Streisand. Agora a janela termina com o corte antigo e começa numa frase inteira (`_fit_ending`).
  - **Folga das bordas:** os 0,45 s de folga invadiam a frase seguinte, e "Tanto é" aparecia no fim da legenda. A folga agora para antes da frase vizinha (`_no_bleed`).
- **Testes novos:** 2, em `backend/tests/test_ia_claude_textos.py`.

## O que continua errado

1. **(Resolvido na rodada claude-v4.)** **Começo do efeito Streisand:** o corte 9 começa em "Só que nessa ficou público". Na parte 1, o trecho do Claude para esse lance foi descartado como "já cortado". O Claude não guarda a janela que propõe, então não dá para ver se ela começava em "E a Barbara Streisand". **Sugestão:** gravar as janelas propostas no resumo da seleção.
2. **(Resolvido na rodada claude-v4.)** **Revisão deixa passar cortes fracos:** a revisão dos cortes dos sinais manteve o corte do Alan, de 18 s e sem contexto.
3. **(Resolvido na rodada claude-v4.)** **Momento marcado sem lance:** o corte 13 da CNN continua terminando no meio da frase ("complicar ela ainda"). Nesse caso a janela é a da marca, porque o Claude não propôs um trecho ali.
4. **(Resolvido na rodada claude-v4.)** **Corte só com a pergunta:** o corte 14 da CNN (Japão) tem a pergunta sem a resposta.
5. **(Resolvido: layout nas correções finais de 18/11; capa com texto na rodada claude-v4.)** **Layout:** o `facecam_split` no corte 15 ainda amplia um rosto borrado. A capa JPG continua sem o `texto_da_capa`.
6. **Legenda:** ainda sai "o dia Uma linha" quando a transcrição não tem ponto.
7. **Ordem dos vídeos:** o "Refazer com IA" vídeo por vídeo depende da ordem. O momento marcado, refeito antes da parte, troca primeiro o corte da parte.

## Melhores cortes com o Claude

1. `C:\Clipador\testes-reais\link-twitch-felps\claude-v2\corte-012.mp4`: a linha internacional de data, do "O tempo no mundo é doido" até "É idiota." 57 s, −13,7 LUFS.
2. `C:\Clipador\testes-reais\link-youtube-cnnbrasil\claude-v2\corte-015.mp4`: "A gente precisa desnaturalizar o fracasso escolar". 45 s, −13,5 LUFS.
3. `C:\Clipador\testes-reais\link-youtube-cnnbrasil\claude-v2\corte-016.mp4`: escola e família, com a corresponsabilização. 55 s, −14,2 LUFS.

## Arquivos desta etapa

- **Cortes v2:**
  - `C:\Clipador\testes-reais\link-twitch-felps\claude-v2\` e `C:\Clipador\testes-reais\link-youtube-cnnbrasil\claude-v2\`;
  - cada pasta tem mp4, srt, capas, `cortes.json`, `custo-e-tempo.json` e `rodada-rotas-do-painel.jsonl` (estimativa e custo real de cada vídeo).
- **Scripts, quadros e 1ª tentativa:** `C:\Users\lcas0\AppData\Local\Temp\claude\f6f71acbc66d8aa1\7fe1869f-dc08-48f8-a899-9da64eba89a5\scratchpad\claude-v2\`
  - scripts: `preparar.py`, `motor.ps1`, `rodar.py` e `exportar_claude.py`;
  - quadros: `frames\`;
  - 1ª tentativa: `tentativa-1\`.

## Testes desta etapa

| Comando | Resultado |
|---|---|
| `cd C:\Clipador\backend ; .\.venv\Scripts\python.exe -m pytest -q` | **571 passed** (9 min 26 s; 569 antes + 2 novos) |
| `cd C:\Clipador\frontend ; npm run build` | exit 0 (`tsc` e vite; só o aviso de pacote acima de 500 kB) |
| `cd C:\Clipador\desktop ; npm run smoke` | **1ª vez: exit 1**, falha no teste de gravação. O trecho nº 2 do padrão, com 3 s e não final, saiu "closed" com "Trecho vazio ou curto demais" em vez de "discarded". **2ª vez: exit 0, `[smoke] OK`.** Não mexi no código de gravação: é uma corrida que depende da carga da máquina e ainda está aberta. |
| `powershell -ExecutionPolicy Bypass -File C:\Clipador\scripts\build_desktop.ps1` | exit 0. Gerou `C:\Clipador\desktop\dist\Clipador-Setup-0.1.0.exe` (342 MB), sem assinatura e não instalado |
| `C:\Clipador\desktop\dist\win-unpacked\Clipador.exe --smoke` | **exit 0**, `"ok": true` |

Os logs estão em `C:\Users\lcas0\AppData\Local\Temp\claude\f6f71acbc66d8aa1\7fe1869f-dc08-48f8-a899-9da64eba89a5\scratchpad\claude-v2\`: `pytest-full.log`, `smoke-normal.log` (a falha), `smoke-normal2.log` e `build-desktop.log`.

## Correções finais e instalação (18/11)

- **Layout dos cortes da CNN:** a "webcam" detectada era a cabeça da convidada no alto e no meio do quadro. Agora uma área no meio da largura não conta como webcam. Com isso, o corte 15 passa a usar o quadro inteiro com fundo desfocado (`fit`) em vez de ampliar um rosto borrado. Conferi com `analyze_framing` no trecho real; o mp4 desta pasta não foi renderizado de novo.
- **Smoke intermitente:** uma sobra de 3 s quase sem bytes, que não era o último trecho, ficava "closed" com erro. Agora é descartada sem erro. Um trecho longo sem bytes continua mostrando o erro. Acrescentei 2 testes.
- **Testes:**
  - pytest: 571 aprovados, mais os 4 novos, aprovados à parte.
  - Pacote novo: `Clipador.exe --smoke` terminou com exit 0.
- **Instalação:** instalado no PC em 18/11 às 14:56. Ao abrir, o motor respondeu em `/api/health`, o banco ganhou as tabelas da gravação ao vivo e a chave continua salva.

---

# Bordas dos cortes e capa (rodada claude-v4)

Data: 18/11/2026. Mesmas duas lives, reprocessadas do zero numa cópia nova (`scratchpad\claude-v4\data`) pelas rotas do painel (`GET`/`POST /api/videos/{id}/ai-redo`, vídeos 1 a 8 em ordem), com `claude-opus-5-5`. Cortes em `C:\Clipador\testes-reais\link-twitch-felps\claude-v4\` e `C:\Clipador\testes-reais\link-youtube-cnnbrasil\claude-v4\`.

## O que mudou

- **Bordas** (`ai/bordas.py`, novo): um único ajuste de bordas para toda janela final, qualquer que seja a origem.
  - O corte começa e termina em frase (ou pausa). Fala em andamento no início do vídeo nunca abre um corte.
  - Contexto e fecho são obrigatórios. Se os dois não cabem em 59 s, o corte é vetado, com o motivo registrado.
  - Pergunta sem resposta é estendida até a resposta ou vetada.
- **Seleção** (`ai/selection.py`, `pipeline.py`, `live.py`, `api/ia.py`):
  - A revisão do Claude vê 30 s antes e 30 s depois do corte.
  - Cortes de origens diferentes são comparados com a mesma regra, nas duas direções.
  - Marca vetada nas bordas devolve o momento à parte dona da live. O "Refazer com IA" reabre a marca.
  - Proposta forte do Claude (nota a partir de 65) ganha vaga extra.
  - Quando um corte substitui outro do mesmo lance, o fecho do corte antigo é mantido.
  - As propostas do Claude e as decisões da revisão ficam guardadas para auditoria.
- **Legenda:** ponto e maiúscula entre segmentos do Whisper ("o dia. Uma linha") e maiúscula na primeira palavra do corte.
- **Capa:** o quadro sai limpo (antes da legenda, do gancho e do logo) e recebe o `texto_da_capa`, escrito fora do rosto. Ao editar o texto no painel, a capa é refeita em cerca de 0,1 s, sem renderizar o vídeo de novo.
- **Correção no fechamento (motor):** a suíte do pytest falhava às vezes ("database disk image is malformed", ou uma tarefa sem terminar "succeeded"). A causa é o detector de rosto YuNet do OpenCV 5.0. Criar e soltar um detector a cada chamada, com o pool de threads ligado, corrompia de vez em quando o índice do WAL do SQLite em memória (o `-shm`). Os arquivos do banco continuavam íntegros, mas a tarefa daquele momento falhava e ia para nova tentativa. Isso valia também para o programa instalado.
  - **Correção:** um detector por tamanho, criado uma vez e reaproveitado, com o OpenCV numa thread só (`media/analysis.py`, `live.face_finder`).
  - **Medição** (test_api + test_capa_texto, 4 processos em paralelo): antes, 6 de 24 execuções falharam; depois, 0 de 16. A detecção dá o mesmo resultado de antes.
  - **Teste novo:** `tests/test_opencv_uma_thread.py`.

## Notas por corte (0 a 10)

Notas do avaliador da v4, que deu nota à v2 e à v4 com o mesmo critério. Ele olhou quadros, capas, SRT, transcrição com tempos e energia do áudio nas bordas, sem ouvir os vídeos.

| Lance | v2 | v4 | Observação |
|---|---|---|---|
| felps: efeito Streisand | 4,5 (9) | **7,5** (10) | Começa em "E a Barbara Streisand", termina em "absolutamente mais.". Perdeu a introdução que o Claude propôs. |
| felps: linha internacional de data | 7,5 (12) | **8,0** (12) | Melhor corte: de "Existe uma linha" a "É idiota.". Capa com close borrado. |
| felps: Linha de Data na Bahia | — | **5,0** (13) | Corte novo. Começa num fragmento com 2,8 s sem fala e corta a última palavra ("mar"). |
| felps: plano contra o Alan | 2,5 (10) | vetado | — |
| CNN: respeito e confiança | 4,0 (13) | **6,5** (17) | Agora termina em "ainda mais.". O começo não diz quem fala. |
| CNN: pais na escola no Japão | 2,5 (14) | vetado | Pergunta sem resposta, não sai mais. |
| CNN: fracasso escolar / indignação | 6,0 (15) | **6,0** (18) | Ganhou a conclusão, mas perdeu a tese ("desnaturalizar o fracasso escolar"). |
| CNN: escola e família | 6,5 (16) | **7,0** (19) | Mesma janela; agora com texto na capa. |
| CNN: direção da escola | — | **6,5** (16) | Corte novo, de baixa energia. |
| **Média dos cortes entregues** | **4,8** (7 cortes) | **6,6** (7 cortes) | Na v3 foram 3 cortes, com média 7,2. |

## Gasto real

| Rodada | Custo | Chamadas |
|---|---|---|
| claude-v3 (ordem direta e conferência da ordem inversa) | US$ 0,99395 | 36 |
| **claude-v4** | **US$ 0,799632** | **34** |
| **Total das duas** | **US$ 1,793582** | 70 |

Os valores foram conferidos com `llm.month_spend_usd()` em cada cópia.

Na claude-v4, os cortes exportados custaram US$ 0,38098 no felps e US$ 0,37883 na CNN. Mais US$ 0,03983 foram gastos nos cortes 14 e 15, que foram apagados.

O gasto que não ficou em nenhum corte:
- **cortes 9 e 11:** renderizados e com textos pagos, e depois substituídos pela parte dona;
- **parte 6 da CNN:** selecionada duas vezes (US$ 0,1263 a mais).

## O que continua errado

1. **Fim do corte 13 (Bahia):** segue o `t0` do Whisper e corta a última palavra ("mar"). O fim deveria cair no silêncio real do áudio.
2. **Limite de 59 s rígido:** a janela da tese do fracasso escolar (59,14 s) foi vetada inteira, em vez de perder uma pausa interna de 2,6 s.
3. **Troca de corte do mesmo lance:** para alcançar o fim do corte antigo, `_keep_old_ending` tira a linha de contexto do Claude. A introdução do Streisand e a tese da CNN 18 saíram assim.
4. **Ordem do "Refazer com IA":** ainda importa na CNN. Saem 4 ou 3 cortes conforme a ordem, porque "Escola e família", com nota 64, fica sem vaga quando a parte roda antes da marca.
5. **Gasto à toa:** o corte da marca é renderizado e pago antes de a parte dona rodar. O veto de uma marca reseleciona a parte, e o "Refazer com IA" seguinte paga essa seleção de novo.
6. **Layout e capa:**
   - o `fill` do corte 13 tira da tela o mapa de que ele fala;
   - as capas 11 e 12 são closes borrados;
   - a capa 13 tem a barra do navegador.
7. **Legenda:**
   - pontos inventados no meio da frase ("a linha." / "Internacional da data");
   - "ontem Eu vou aí";
   - "escola" / "-família" separados em duas linhas.
8. **Tipo do corte:** `guess_kind` marcou o corte 18 (painel sério) como "engracado", porque "que isso" casou dentro de "à medida que isso".
9. **Textos:** títulos e capas usam palavras que não estão na fala ("REUNIÃO NUNCA MAIS", "MONTAR O TIME CERTO", "o Brasil aceita").

## Melhores cortes da claude-v4

1. `C:\Clipador\testes-reais\link-twitch-felps\claude-v4\corte-012.mp4`: linha internacional de data. Nota 8,0, 55,2 s, −13,6 LUFS.
2. `C:\Clipador\testes-reais\link-twitch-felps\claude-v4\corte-010.mp4`: efeito Streisand. Nota 7,5, 53,9 s, −13,5 LUFS.
3. `C:\Clipador\testes-reais\link-youtube-cnnbrasil\claude-v4\corte-019.mp4`: escola e família. Nota 7,0, 55,2 s, −14,2 LUFS.

**Folha de capas:**
- `C:\Clipador\testes-reais\folha-capas-claude-v4.jpg`: as 7 capas entregues, lado a lado;
- comparação antes e depois da capa com texto, na cópia claude-v2: `C:\Users\lcas0\AppData\Local\Temp\claude\f6f71acbc66d8aa1\7fe1869f-dc08-48f8-a899-9da64eba89a5\scratchpad\capas-v3\folha-antes-depois.jpg`.

## Testes de fechamento

| Comando | Resultado |
|---|---|
| `cd C:\Clipador\backend ; .\.venv\Scripts\python.exe -m pytest -q` | **1ª vez: 1 failed, 624 passed** (356,8 s): `test_auto_mode_does_not_approve_a_render_that_missed_saved_edits`, pelo banco corrompido descrito acima. **Depois da correção: 628 passed** em 394,8 s (625 + 3 testes novos), exit 0. |
| `cd C:\Clipador\frontend ; npm run build` | exit 0: `tsc` e vite, 103 módulos, 1,06 s. Só o aviso de pacote acima de 500 kB (583 kB). |
| `cd C:\Clipador\desktop ; npm run smoke` | **exit 0 na 1ª vez**, `[smoke] OK` |
| `powershell -ExecutionPolicy Bypass -File C:\Clipador\scripts\build_desktop.ps1` | exit 0 em 3,4 min. Gerou `C:\Clipador\desktop\dist\Clipador-Setup-0.1.0.exe` (358.730.169 bytes, "342 MB"), sem assinatura e **não instalado**. O pacote leva `media/cover.py` e a correção do detector. |
| `(Start-Process C:\Clipador\desktop\dist\win-unpacked\Clipador.exe --smoke -Wait -PassThru).ExitCode` | **0** em 129 s, com `"ok": true` |

# GTA 6 (18/11)

Preparação para clipar a live de GTA 6 do amigo no YouTube (o jogo libera à 0h de 19/11). Tudo o que é de GTA 6 só vale para o jogo "GTA VI"; os outros jogos não mudam e há teste que confere isso. Guia do operador: `C:\Clipador\docs\live-gta6-hoje.md`; especificação: `C:\Clipador\docs\playbook-gta6.md`.

## Rodada 1: padrão GTA 6

- Perfil `GAME_PROFILES["GTA VI"]`, briefing e vetos da seleção, metadados com crédito e "GTA VI é da Rockstar Games/Take-Two.", gancho amarelo com complemento entre parênteses, modelo "GTA 6 (cortes de live)" no painel, botões de rótulo (Primeira vez, Bug, Polícia, Reação, Engraçado), F9 = "Bug", F10 = "Polícia" e leitura do chat do YouTube.
- Teste com o Claude real numa cópia dos dados (live do Felps, não é gameplay de GTA): 7 cortes (23, 24 e 26 a 30), US$ 0,8675. Durações de 35 a 43,6 s, todos os 7 títulos com "NO GTA 6" mesmo em trechos de conversa, e legenda pequena (~60 px).
- Cortes: `C:\Clipador\testes-reais\gta6-formato\` (`cortes.json`).

## Rodada 2: correções

- **Visual:** legenda de ~85 px no meio da área do jogo (y = 0,70) e gancho de ~85 px começando na emenda câmera/jogo, sem cobrir o rosto. Se o rosto some da câmera marcada (troca de cena), o corte inteiro vai para "quadro inteiro com fundo desfocado", com o motivo gravado.
- **Duração:** o perfil passou a 12 a 40 s (ideal 28 s). A IA mira 20 a 35 s, e a janela é aparada sozinha para até 35 s sem cortar frase nem lance ("aparado de N s para a duração ideal do jogo").
- **Textos:** o título não diz mais "no GTA 6" quando o trecho é conversa. Usa "GTA 6 | NOME: …" ou "na live de GTA 6". O rótulo da marca vai para a revisão da IA.
- **Painel:**
  - a dica do campo de chat explica o caso do YouTube;
  - o grupo de botões passou a se chamar "Marcar e dizer o que foi".
- **Correção do chat do YouTube:** com o campo do canal da Twitch vazio, o painel mandava o chat desligado, e o chat do YouTube nunca era lido.
- **Teste com o Claude real** nos mesmos 4 vídeos:
  - 6 cortes (31 a 36), US$ 0,4826;
  - durações de 20,5 / 33,4 / 40,0 / 35,4 / 28,5 / 30,6 s;
  - nenhum título com "NO GTA 6";
  - o corte 36 passou para quadro inteiro, pela troca de cena;
  - nenhum corte termina no meio de uma palavra.
- Cortes: `C:\Clipador\testes-reais\gta6-formato-r2\` (`cortes.json`, `folha_todas.png` e uma folha por corte).

**Gasto real das duas rodadas:** US$ 0,8675 + US$ 0,4826 = **US$ 1,3501**.

## O que continua em aberto

1. **Efeito Streisand partido:** o corte 32 foi aparado para não encostar no corte 31 (marca "Reação"). Depois o corte 33 substituiu o 31, e o trecho 193,2–202,4 s da live (a virada "Aí sim, todo mundo viu a foto") ficou fora de todos os cortes. O certo seria reabrir a janela de quem foi aparado por um corte que depois foi substituído.
2. **Corte 33 com 40,0 s:** a revisão da IA (`_judge_signal_cuts` → refit) esticou para 40 s um corte que já tinha sido aparado para 26,6 s. Esse refit não respeita o ideal de 35 s.
3. **Marca "Reação" sem corte próprio:** o corte 31 saiu com "Nenhum lance detectado" e acabou rejeitado pela substituição.
4. **Troca de cena:** vale para o corte inteiro. Não troca o layout no meio do corte e não roda quando o início ou o fim muda no editor.
5. **Não verificado:**
   - posição em relação ao minimapa e ao HUD reais do GTA 6 (não há gameplay real);
   - chat do YouTube ao vivo no .exe.
6. **Para decidir:** os botões rápidos e o F9/F10 aparecem em qualquer gravação, não só nas de GTA VI.
7. O complemento do gancho encosta na borda de cima do vídeo no layout de quadro inteiro.

## Testes de fechamento (18/11, ~21h)

| Comando | Resultado |
|---|---|
| `cd C:\Clipador\backend ; .venv/Scripts/python.exe -m pytest -q` (com `CLIPADOR_IGNORE_ROOT_ENV=1`) | **695 passed** em 388,09 s, exit 0 |
| `cd C:\Clipador\frontend ; npm run build` | exit 0, 105 módulos, 1,05 s. Só o aviso de pacote acima de 500 kB (587,82 kB). |
| `cd C:\Clipador\desktop ; npm run smoke` | exit 0, `[smoke] OK` em 2 min 9 s (o Clipador instalado foi fechado antes) |
| `powershell -ExecutionPolicy Bypass -File C:\Clipador\scripts\build_desktop.ps1` | exit 0 em 197 s. Gerou `C:\Clipador\desktop\dist\Clipador-Setup-0.1.0.exe` (358.750.635 bytes, "342 MB"), sem assinatura e **não instalado**. |
| `(Start-Process C:\Clipador\desktop\dist\win-unpacked\Clipador.exe -ArgumentList '--smoke' -Wait -PassThru).ExitCode` | **0** em 131 s, com `"ok": true` |

O Clipador instalado continua sendo a versão antiga, sem as correções desta noite (a do chat do YouTube inclusive). Para usá-las na live, é preciso instalar `Clipador-Setup-0.1.0.exe`.

## Rodada 3: marcas do operador (18/11, ~22h)

**O que mudou** (`backend/clipador/ai/selection.py` e `backend/clipador/pipeline.py`; testes em `backend/tests/test_marcas_do_operador.py`, 9 testes): um corte de marca F8/rótulo passou a ser protegido. Outro corte só o substitui se contiver inteiro o trecho da tecla −5 s até a tecla +2 s (ou a janela da marca, se for menor), e nesse caso leva o rótulo junto. Se não contiver, não junta com a marca e é aparado para fora dela (com as bordas refeitas em começo e fim de frase) ou sai. Uma marca nova também não é descartada nem aparada até perder o momento marcado, a não ser que outro corte da live já tenha esse momento inteiro. Quando a tecla fica fora do corte da marca, o trecho protegido é a janela inteira do corte (antes saía invertido e deixava qualquer candidato substituir a marca). Todo aparo de vizinho grava `aparado_por` e `janela_antes_do_aparo`; se o corte que limitou for substituído, o vizinho ganha no motivo o aviso "a virada pode ter ficado de fora (…); confira". Isso fecha os itens 1 e 3 de "O que continua em aberto" no caso testado; o item 2 não teve mudança de código (contexto e fecho pedidos pela IA somam 39,6 s, mais que o ideal de 35 s). **Teste com o Claude real** numa cópia nova dos dados (mesmos 4 vídeos, marcas "Reação" e "Bug"): 5 cortes ativos (31 a 35), todos 1080x1920, durações 20,5 / 33,4 / 35,65 / 19,6 / 35,0 s, nenhum título com "no GTA 6", nenhum corte terminando no meio de palavra. O corte 31 (marca "Reação", 193,22–213,73 s da live) ficou ativo e começa exatamente em "Aí sim, todo mundo viu a foto"; o 32 termina logo antes, com a janela de antes do aparo registrada. **Gasto:** US$ 0,4653 (0,0976 + 0,1221 + 0,0900 + 0,1557); total das três rodadas US$ 1,8154. **Cortes:** `C:\Clipador\testes-reais\gta6-formato-r3\` (`corte-31.mp4` a `corte-35.mp4`, capas e `cortes.json`). **Continua aberto:** (a) na marca "Bug" (tecla em 431,68 s) nenhum corte ativo contém o instante da tecla: o corte da marca (33, 379,54–415,53 s) termina 16 s antes, num lance que é o certo pelo conteúdo; exigir a tecla dentro do corte é decisão de produto e a busca de 60 s antes da tecla não mudou; (b) o vizinho aparado só ganha o aviso, não é reaberto nem renderizado de novo, e o aviso só sai se o vizinho foi criado antes do corte que substitui; (c) o refit da IA ainda pode fazer um corte aparado crescer de volta para dentro da marca, abaixo da trava de 30% de sobreposição; (d) o corte 35 saiu em quadro inteiro (mapa com câmera pequena); (e) o rótulo que passa para o corte substituto não vira campo próprio do corte.

**Fechamento da rodada 3** (~22h): suíte inteira do backend **704 passed** em 381,69 s (com `CLIPADOR_IGNORE_ROOT_ENV=1` e `CLIPADOR_DATA_DIR` numa pasta vazia do scratchpad); `npm run build` do painel ok (105 módulos, 1,00 s, só o aviso de pacote de 587,82 kB); `npm run smoke` do desktop `[smoke] OK`, exit 0, sem precisar fechar o Clipador instalado; `build_desktop.ps1` exit 0, gerou de novo `C:\Clipador\desktop\dist\Clipador-Setup-0.1.0.exe` (358.752.255 bytes, 22h04), **não instalado**; `Clipador.exe --smoke` da pasta `win-unpacked` com ExitCode **0**. O Clipador instalado continua na versão antiga: para levar as correções desta noite (chat do YouTube e marcas protegidas) para a live, é preciso instalar esse Setup.
