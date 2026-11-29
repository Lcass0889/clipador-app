# Clipador para Windows (programa .exe)

O Clipador é um programa de Windows: janela própria, ícone na bandeja, notificações do sistema e instalador.
Por dentro ele traz um motor (Python + FFmpeg) e o painel; o programa inicia tudo sozinho, mantém rodando em
segundo plano e integra com o Windows. Você não precisa de navegador, de Python nem de linha de comando.

## Instalar

1. Execute `Clipador-Setup-<versão>.exe`. A instalação é por usuário (não pede administrador) e deixa
   escolher a pasta.
2. Abra o **Clipador** pelo atalho. Na primeira vez o programa leva alguns segundos para iniciar o motor.
3. Crie o usuário administrador (fica só neste computador).

O instalador não é assinado digitalmente. Em outro computador o Windows SmartScreen pode avisar
“aplicativo não reconhecido”: clique em **Mais informações → Executar assim mesmo**.

Para atualizar, execute o instalador da versão nova por cima: ele fecha o Clipador se estiver aberto, troca os
arquivos do programa e mantém a pasta de dados, as chaves e os atalhos. Depois é só abrir de novo.

Instalação sem perguntas (pasta padrão `%LOCALAPPDATA%\Programs\Clipador`): `Clipador-Setup-<versão>.exe /S`.

Não quer instalar? A pasta `desktop\dist\win-unpacked` já contém o `Clipador.exe` pronto para rodar.

## O que vem dentro

| Componente | Observação |
|---|---|
| Motor em Python 3.12 e dependências | Embutido; não precisa ter Python nem o Visual C++ Redistributable instalados |
| FFmpeg e ffprobe | Embutidos; não precisa estar no `PATH` |
| Painel | Mostrado na janela do programa, com barra de título própria |
| Aceleração NVIDIA (CUDA) | **Opcional**, instalada pelo próprio programa (cerca de 2 GB) |

A codificação de vídeo pela placa NVIDIA (NVENC) funciona sem o pacote opcional. O pacote acelera a
**transcrição**; sem ele a transcrição roda no processador, mais devagar.

## Onde ficam os seus dados

| O quê | Onde |
|---|---|
| Vídeos, cortes, banco, modelos, logs | `%LOCALAPPDATA%\Clipador\data` (pode trocar em Configurações → Programa) |
| Chaves e ajustes das integrações | `config.env` dentro da pasta de dados |
| Preferências da janela | `%APPDATA%\Clipador\desktop-config.json` |
| Aceleração NVIDIA | `%LOCALAPPDATA%\Clipador\gpu` |

Desinstalar ou atualizar o programa **não apaga** a pasta de dados. Ela precisa ficar **fora da pasta onde o
Clipador está instalado**: o que fica dentro da instalação pode ser apagado numa atualização ou desinstalação,
então o programa não aceita uma pasta de dados ali.

## Chaves das integrações

Em **Configurações → Chaves e integrações** você cola as chaves (YouTube, Instagram, TikTok, Claude) sem
editar arquivo nenhum. Chaves secretas nunca são mostradas de volta: o painel só indica “Configurada”.
O passo a passo para obter cada chave está em [integracoes.md](integracoes.md).

Os endereços de redirecionamento do OAuth dependem da porta do programa (padrão 8000):

```
http://localhost:8000/api/oauth/youtube/callback
http://localhost:8000/api/oauth/instagram/callback
http://localhost:8000/api/oauth/tiktok/callback
```

Se trocar a porta em Configurações → Programa, atualize esses endereços no painel de cada plataforma.

## Usar o Claude sem sair do programa

Depois de colar a chave da Anthropic em **Configurações → Chaves e integrações → Inteligência artificial**:

- **Testar chave** faz uma chamada mínima ao Claude (modelo configurado, esforço baixo, resposta curta) e diz,
  em português, se funcionou ou o que falta: chave inválida, conta sem crédito, chave sem permissão para o
  modelo, modelo não encontrado, limite de requisições ou falta de internet. A chave nunca volta na resposta.
  O teste custa uma fração de centavo (cerca de US$ 0,001 com `claude-opus-5-5`) e entra no gasto do mês.
- **Gasto com IA**: “Este mês: US$ X de US$ Y (limite)” aparece no mesmo grupo e no **Painel**. O botão
  “Mudar limite” grava o mesmo campo `CLIPADOR_MONTHLY_BUDGET_USD` do grupo “Limites” (0 = sem limite). Ao
  atingir o limite, o Clipador para de chamar o Claude e volta para as regras locais até o mês virar.
- **Refazer com IA** na página do vídeo: a IA escolhe os momentos de novo. Antes de confirmar, a janela mostra
  o custo estimado (esperado e teto) e quais cortes serão substituídos: só os automáticos ainda pendentes.
  Aprovados, rejeitados, manuais, cortes longos, variações e cortes com publicação ficam como estão.
- **Refazer com IA** no editor do corte: reescreve só os textos (título, gancho na tela, descrição, legendas e
  hashtags), com a estimativa antes. Não mexe em corte aprovado nem em corte com publicação. Se o gancho mudar,
  o corte fica marcado para renderizar de novo (o gancho é gravado no vídeo).

Custos medidos com `claude-opus-5-5` em partes reais de live (5,5 a 6,5 min): refazer os textos de um corte,
cerca de US$ 0,03; refazer a seleção de uma parte, US$ 0,08 (incluindo os textos do corte novo). A estimativa
usa as últimas chamadas desta instalação para ficar mais precisa com o uso.

## Tudo dentro do programa

Você não usa o Clipador pelo navegador. O painel só abre na janela do programa: se alguém digitar o endereço
local num navegador, aparece apenas um aviso para abrir o Clipador. Links para fora — um vídeo de referência no
YouTube, um post que você publicou — abrem numa janela do próprio programa, separada do painel.

## Cortes prontos (você posta)

O Clipador não precisa de conta conectada: cada corte que termina de renderizar é salvo sozinho em
**Vídeos\Clipador\<data> - <live>\**, com três arquivos:

- `corte-012 - TÍTULO.mp4`: o vídeo pronto;
- `corte-012 - TÍTULO.jpg`: a capa;
- `corte-012 - TÍTULO.txt`: título, descrição e hashtags para YouTube, TikTok e Instagram, prontos para colar.

O botão **Cortes prontos**, no Painel e na Biblioteca, abre essa pasta. No editor de cada corte, **Salvar vídeo**
e **Copiar texto** fazem o mesmo para um corte só.

- **Proteção contra ransomware do Windows ligada:** ela bloqueia programas desconhecidos na pasta Vídeos. Nesse
  caso, os cortes vão para **<sua pasta de usuário>\Cortes do Clipador**.
- **Corte repetido:** se um corte tem a mesma fala de um corte anterior do projeto (live "24 horas" que
  retransmite trechos), ele vai para a subpasta `repetidos`, e o .txt diz de qual corte ele é cópia.
- Rejeitar ou excluir um corte tira os arquivos dele da pasta. Renderizar de novo troca os arquivos.

## Conectar contas

É a **única** etapa que usa o navegador padrão. Ao clicar em **Conectar**, a tela de autorização da plataforma
abre no navegador; depois de autorizar, ele mostra “Conta conectada”, você fecha a aba e o Clipador atualiza a
lista sozinho.

Isso não é escolha do Clipador: Google, Meta e TikTok bloqueiam login feito dentro de janelas embutidas em
programas. É um passo por conta (e a cada 7 dias no YouTube enquanto o app do Google estiver em modo de teste).

## Segundo plano e bandeja

Publicações agendadas só saem com o Clipador aberto. Por isso, ao fechar a janela o programa pergunta, uma
única vez, se deve continuar na bandeja. Pelo ícone da bandeja você abre a janela, pausa a automação, abre a
pasta de dados, liga “Iniciar com o Windows” ou encerra de vez. Durante uma gravação de live, a bandeja também
marca momentos e para a gravação.

Se o computador estiver desligado no horário de uma publicação, ela sai assim que o Clipador voltar a rodar.

## Gravar uma live enquanto ela acontece

Em **Gravar live**, escolha o projeto e **como gravar**, a qualidade e o tamanho das partes, confirme que tem
autorização para cortar a live e clique em **Começar a gravar**. Há dois modos:

| Modo | Como funciona | Você precisa |
|---|---|---|
| **Link da live** (recomendado, padrão) | Cole o link da live da Twitch, do YouTube ou do Kick. O Clipador abre a live num player escondido dentro do próprio programa, como um espectador, e grava a imagem e o som que tocam nele. | Só deixar o Clipador aberto. Pode minimizar, fechar na bandeja, usar o PC para outra coisa e deixar o PC sem som (ou o Clipador mudo no Mixer de volume do Windows). |
| **Tela ou janela** | Grava a tela ou a janela escolhida e o som do computador inteiro. | Deixar a live à vista (atrás de outras janelas, mas não minimizada) e tocando só ela no PC. |

### Pelo link da live

- Links aceitos: o canal da Twitch (`twitch.tv/canal`, também o do player `player.twitch.tv/?channel=canal`), a live
  do YouTube (`youtube.com/watch?v=...`, `youtu.be/...`, `youtube.com/live/...` ou `youtube.com/@canal/live`, que
  pega a live que estiver no ar no canal) e o canal do Kick (`kick.com/canal`). Vídeo já gravado, clipe e Shorts
  não são aceitos. O painel mostra a plataforma e o canal assim que você cola o link.
- Com link da Twitch, o canal do chat é preenchido sozinho pelo link. Lives do YouTube e do Kick não têm leitura
  de chat; se a mesma live passa também na Twitch, informe o canal de lá.
- Não sai som nenhum no PC: o som vai do player direto para a gravação. Discord, música e avisos do Windows não
  entram nos cortes.
- O player escolhe a maior qualidade que a live oferece (até 1080p). Na Twitch os primeiros segundos vêm em
  qualidade baixa; a gravação só começa quando a imagem sobe. Anúncio no começo do YouTube é pulado ou esperado.
- Durante a gravação, o painel mostra o estado do player: **abrindo a live**, **tocando ao vivo**, **anúncio**,
  **carregando o vídeo**, **pausado**, **live fora do ar** ou **com problema**, mais a prévia da imagem. Se o vídeo
  parar, o Clipador recarrega o player sozinho na mesma gravação.
- Quando a live acaba (fora do ar por mais de 3 minutos), a gravação termina sozinha com um aviso, e tudo o que
  foi gravado continua sendo cortado.
- Continuar uma gravação interrompida usa o mesmo link, sem escolher janela.
- Limites: lives só para inscritos ou com restrição de idade não abrem (o player não entra na sua conta), e vídeo
  com proteção contra cópia (DRM) sai preto. Na Twitch, o anúncio vem dentro do próprio vídeo e pode aparecer
  num corte; é só rejeitar esse corte.

### Em qualquer modo

- O Clipador grava em partes (10 min por padrão) que se sobrepõem um pouco, para nenhum lance ficar dividido.
  Cada parte que termina já passa por transcrição, análise e seleção: os cortes aparecem durante a live.
- Marque os lances bons em qualquer programa (ou pelo painel e pela bandeja). Os momentos marcados passam na
  frente das partes na fila e o corte fica pronto em alguns minutos:

  | Tecla | O que recorta |
  |---|---|
  | **F8** | 1 min antes e 20 s depois |
  | **Shift+F8** | lance curto: 30 s antes e 10 s depois |
  | **Ctrl+F8** | lance longo: 3 min antes e 30 s depois |
  | **Ctrl+Shift+F8** | desfaz a última marca (até 10 s depois) |

  Duas marcas no mesmo lance viram uma só. No painel dá para dar um rótulo à marca (ele vira dica para o título).
  Cada marca fica guardada no próprio PC antes de ir para o motor, então nenhuma se perde se o motor reiniciar.
- **Chat da Twitch ao vivo:** informe o canal no formulário e o Clipador lê o chat público (só leitura, sem login,
  sem enviar nada). Quando o chat explode de rir ou pede "clipa", aparece uma **sugestão** com **Cortar agora** e
  **Ignorar**: sugestão só vira corte quando você aceita.
- O bloco **Saúde** mostra uma prévia da área gravada (ou do player, no modo link), o nível do som, os quadros por segundo, o codificador e
  quantas horas ainda cabem no disco, e avisa quando o som some, a imagem fica preta ou parada, ou a janela muda
  de tamanho. A bandeja fica amarela quando há aviso.
- Se a janela da live fechar ou o gravador cair, o Clipador tenta voltar sozinho na mesma gravação (procura a
  janela pelo título; no modo link, recarrega o player). Uma gravação interrompida nas últimas 12 h pode ser
  continuada pelo painel.
- Durante a gravação o PC não suspende. No modo tela, os avisos do Windows ficam sem som e, gravando a tela
  inteira, a janela do Clipador fica fora da captura.
- Os cortes da live aparecem na própria tela de gravação, com **Aprovar** e **Rejeitar** (teclas A e R).
- Só no modo tela: em **O que vai para os cortes**, escolha **Só a área da live** e ajuste o retângulo em volta do player: assim
  abas, barra do navegador, chat e a barra de título da janela ficam fora dos cortes. A última área usada fica
  guardada para a próxima gravação.
- Só no modo tela: o som gravado é o do computador inteiro, então deixe tocando só a live. A janela da live pode
  ficar atrás de outras, mas não minimizada. Para não depender da tela nem do som do PC, use **Link da live**.
- A gravação continua com a janela fechada na bandeja. Sair do Clipador encerra a gravação com segurança; se o
  computador desligar no meio, o que já foi gravado é cortado quando o programa voltar.
- As partes ficam em `<pasta de dados>\lives`. Em 1080p a 30 qps são até ~3,6 GB por hora (tela parada ocupa bem
  menos; com a área da live a captura é maior e o painel mostra a estimativa). Depois da live, **Liberar espaço** apaga a gravação bruta (só fica disponível quando tudo terminou de ser
  cortado); as partes já processadas e os cortes continuam na biblioteca.

## Adicionar vídeos

No programa, **Adicionar vídeo** abre o seletor de arquivos do Windows (ou arraste os arquivos para a
janela). O vídeo é usado **onde está**, sem cópia: não apague nem mova o original enquanto ele estiver na
biblioteca.

## Gerar o instalador a partir do código

Requisitos: Node.js 22.12 ou mais novo, [uv](https://docs.astral.sh/uv/), FFmpeg no `PATH` e o Microsoft
Visual C++ Redistributable (x64) instalado e atualizado: o script copia dele as bibliotecas `msvcp140` que vão dentro do
programa, para a transcrição funcionar também nos computadores que não têm esse pacote.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1
```

O script compila o painel, monta o Python embutido, copia o FFmpeg e roda o electron-builder.
Saídas em `desktop\dist\`. Para gerar só a pasta (mais rápido):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1 -SomentePasta
```

Para desenvolver a casca sem empacotar:

```powershell
cd desktop
npm install
npm run dev
```

O contrato entre a casca, o motor e o painel está em [desktop-contrato.md](desktop-contrato.md).

## Problemas comuns

| Sintoma | O que fazer |
|---|---|
| “A porta 8000 está em uso” | Outro programa usa a porta. Feche-o ou troque a porta na tela de erro / Configurações → Programa |
| “A pasta de dados está dentro da instalação” | Feche o Clipador, mova a pasta de dados para fora da pasta de instalação, abra o programa e use “Escolher outra pasta” para indicar o novo lugar (a troca não copia nada) |
| O motor não inicia | Use “Abrir pasta de logs” na tela de erro e veja `backend-stdout.log` |
| Transcrição lenta | Instale a aceleração NVIDIA em Configurações → Programa |
| O endereço local mostra “Abra o Clipador” no navegador | É o esperado: o painel só funciona dentro do programa |
| A autorização da conta não abriu | Ela abre no navegador padrão do Windows; confira se há um navegador padrão definido |
