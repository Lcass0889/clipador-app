# Cortes de live no Clipador

O Clipador corta lives de streamers (Twitch, Kick, YouTube Live) do jeito que os canais de cortes fazem: momentos
que funcionam sozinhos, em vídeo vertical para Shorts, Reels e TikTok, e cortes longos horizontais para o YouTube.

Os padrões abaixo vêm de duas fontes, feitas em novembro de 2026:

- **observação quadro a quadro de 38 cortes reais**: 30 verticais e 8 horizontais, de canais como Cortes do Gaules,
  Cellbit Lives, LOUD Coringa, Cortes do Casimito e clipes de CaseOh, Jynxzi e IShowSpeed;
- **pesquisa em fontes públicas**, com cada afirmação conferida por um verificador: ajudas oficiais do YouTube, da
  Twitch, da Meta e do TikTok, estudos com amostra, páginas de canais e ferramentas de corte.

Tudo é ponto de partida ajustável, não garantia de visualização.

## 1. Monte o projeto do streamer

Em **Projetos → Editar → Streamer e live**:

| Campo | Para quê |
|---|---|
| Nome, plataforma e usuário | O nome abre o título e é a primeira hashtag; o link do canal entra nos créditos de toda descrição. |
| Canal oficial de cortes | Só marque se for. Desmarcado, os créditos avisam "canal de cortes não oficial". |
| De quem são as lives | Suas, com autorização ou sem autorização. Veja a seção 7. |
| Cortes por hora de live | Em lives com mais de 30 min a quantidade acompanha a duração (canais de cortes tiram de 5 a 15 por hora). |
| Palavrões | Por padrão o bipe cobre só os 7 primeiros segundos, onde o YouTube é mais rígido com anúncios. |
| Glossário | Corrige o que a transcrição erra sempre igual: nome do streamer, apelidos, jogos, gírias. |
| Câmera do streamer | O overlay da live costuma ser fixo: marque a câmera uma vez e ela vale para todas as lives do projeto. |
| Estilo de edição | **Cortes de live** (padrão) ou **Dinâmico** (zooms, efeitos sonoros e transições). |
| Altura da câmera | Fatia da tela da câmera no layout câmera + jogo (padrão 38%; nos cortes observados, de 29% a 50%). |
| Atraso do chat | Quanto o chat demora para reagir ao lance (padrão 18 s; em VODs da Twitch, de 15 a 35 s). |
| Espera para publicar | Horas mínimas entre a live e a publicação. Ex.: o Gaules só libera cortes 24 h depois do VOD. |
| Estilo dos títulos | **Cortes**: CAIXA ALTA com o nome do streamer, como os canais BR. **Normal**: frase comum. |

## 2. Anexe o chat da live

Os melhores cortes costumam estar onde o chat explode: risadas, "KKKK", spam de emote. Muitos são falas calmas que só o
chat mostra que foram engraçadas. O Clipador não baixa nada das plataformas; você anexa o chat que exportou:

- **TwitchDownloader** (JSON), **chat-downloader** (JSON) ou o `live_chat.json` do **yt-dlp**;
- ou um texto com `[h:mm:ss]` no começo de cada linha.

Dá para anexar ao adicionar o vídeo ou depois, na página dele (painel **Chat da live**). Se o vídeo já foi processado,
use **Refazer a seleção com o chat**. Logs em hora do relógio são alinhados sozinhos ao início do vídeo.

### Clipes dos espectadores (Twitch)

Se a live foi na Twitch e a VOD ainda existe, cole o link dela no painel **Clipes dos espectadores (Twitch)**. O
Clipador lê os clipes que o público fez (início, duração e visualizações; nenhum vídeo é baixado) e:

- junta clipes sobrepostos num momento só e o coloca como candidato, mesmo sem pico de áudio ou fala: é o sinal
  que pega um clutch silencioso;
- reserva até um terço dos cortes para os momentos mais clipados; o resto disputa a vaga pela nota;
- avisa a IA de onde estão esses momentos e registra na justificativa do corte quantos espectadores o cliparam.

Se o arquivo é só um pedaço da live, informe em que ponto da VOD ele começa. Precisa do app da Twitch em
Configurações (veja [integracoes.md](integracoes.md#8-clipes-dos-espectadores--twitch-api-helix)).

## 3. Como os momentos são escolhidos

A seleção combina:

- os picos de volume e de movimento;
- a transcrição, lida pela IA;
- o chat, quando anexado, já descontado o atraso;
- os clipes que os espectadores fizeram da VOD na Twitch, quando carregados.

Além disso:

- quando o streamer pede "clipa isso" (ou "clip that"), o trecho anterior ao pedido vira candidato, sem o pedido no corte;
- trechos que a Twitch silenciou por música ficam de fora;
- cortes não começam em "fala galera" nem em "boa noite chat";
- o corte termina logo depois da reação.

Título e gancho que não batem com o que é falado no trecho são reescritos a partir da fala. A IA indica cada trecho
pelos números das linhas da transcrição, não só por segundos: modelos (sobretudo os locais) erram conta, mas copiam
bem um número que veem.

## 4. O estilo "cortes de live"

O estilo segue o que os cortes observados fazem:

- câmera em cima e jogo embaixo, sem moldura;
- gancho curto, branco com contorno, **na emenda** entre câmera e jogo, nunca em cima do rosto, visível desde o
  primeiro quadro;
- legenda em frases curtas, sem destacar palavra por palavra, logo abaixo do gancho;
- sem zoom no jogo, sem efeitos sonoros, sem transição de entrada e sem tela final: começa no meio da ação e termina na
  reação;
- quando a live troca de cena no meio do corte (cena do OBS, replay, tela de carregamento), o recorte salta junto,
  sem deslizar pela tela.

No editor de cada corte dá para ligar:

- **Foco na reação**: a câmera vai para a tela inteira por 1 a 3 s;
- **Abrir com o melhor momento**: mostra o pico e volta ao início;
- **Manter como título o corte inteiro**;
- **Mostrar o canal do streamer**: pedido das campanhas pagas de cortes.

## 5. Cortes longos horizontais

Nos canais oficiais de cortes de jogo do Brasil, o produto principal em 2026 é o corte longo horizontal: a sessão
inteira, uma história do RP ou um react, com 10 a 45 minutos. Na página do vídeo use **Criar corte longo**:

- escolha o trecho (ou **Sugerir trechos**, que divide a live nas pausas longas);
- **Remover tempo morto** tira fila, carregamento, AFK e silêncio parado;
- o vídeo sai em 1920×1080, com o overlay da live como foi transmitido, entrada suave e sem textos na tela;
- a miniatura é gerada com o rosto do streamer e o texto que você escolher (3 a 6 palavras).

No YouTube ele é publicado como vídeo comum (não Short). O TikTok aceita até 10 min e o Instagram até 15 min.

## 6. Títulos, descrição e hashtags

- **Estilo cortes**: tópico em CAIXA ALTA com o nome do streamer, e emoji só no título da plataforma (nunca na tela).
  Canais oficiais terminam com "| CORTES DO NOME".
- **Hashtags**: no máximo 3 no YouTube e 5 no Instagram e no TikTok (limites atuais), da mais específica para a mais
  geral, sem #fyp nem #viral.
- **Créditos**: toda descrição leva o crédito ao streamer com o link do canal.

## 7. Direitos e monetização (leia)

- A lei de direitos autorais (Lei 9.610/98) exige **autorização prévia e expressa** para cortar a live de outra pessoa.
  Crédito na descrição é atribuição, não autorização.
- Autorizações mudam. O alanzoka não autoriza o uso das lives em outros canais. O Gaules libera cortes 24 h depois do
  VOD. Um podcast revogou a permissão geral a partir de 2026. Guarde a autorização por escrito.
- Mesmo com autorização, o YouTube pode tirar a monetização de canais que só reaproveitam material sem comentário ou
  edição própria. O Instagram e o TikTok mostram menos o que consideram não original. Legenda, zoom, moldura e mudar a
  velocidade não contam como conteúdo original.
- Short com mais de 60 s que recebe reivindicação de direitos autorais fica bloqueado no YouTube. Corte com música de
  fundo, de preferência, até 59 s.
- No Brasil, publicidade de apostas está proibida (MP 1.394/2026), e parceria paga precisa de aviso visível o tempo todo.
