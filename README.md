# Clipador

Programa para Windows que faz **cortes de lives** como um canal de cortes profissional: acha os momentos de uma
live de horas (áudio, imagem, fala e o chat da live), edita cada corte vertical no padrão dos canais de cortes
(câmera em cima, jogo embaixo, gancho na emenda, legenda em frases) e monta cortes longos horizontais para o
YouTube. Publica (ou prepara para publicar) no YouTube, Instagram Reels e TikTok.

Tudo acontece dentro do programa, na sua máquina: o vídeo, a transcrição e a edição não saem do computador.
Só saem as chamadas às APIs que você ligar (IA paga, pesquisa de referências e publicação).

## O que faz

1. **Importa** lives e vídeos do computador (seletor de arquivos ou arrastar para a janela), com o chat exportado da live,
   ou **grava a live enquanto ela acontece** (a tela ou a janela + o som do computador), em partes que já viram
   cortes durante a live; F8 marca um lance para cortar na hora.
2. **Transcreve** com tempo por palavra e detecta o idioma (GPU quando houver); o glossário corrige nomes e gírias.
3. **Analisa** volume, movimento, cortes de cena e o chat (picos de mensagens, risadas, emotes) e, com o link da VOD,
   os clipes que os espectadores fizeram na Twitch; usa a câmera do streamer marcada no projeto ou a detectada.
4. **Pesquisa referências**: Shorts do mesmo jogo com bom desempenho, pontuados sem favorecer só canais grandes.
5. **Seleciona** trechos que funcionam sozinhos: atende "clipa isso", evita trechos silenciados pela Twitch e
   cumprimentos de abertura, termina na reação, quantidade proporcional à duração da live.
6. **Edita** no estilo dos cortes de live (ou no estilo dinâmico): câmera + jogo, gancho na emenda, legenda em frases,
   foco na reação, bipe de palavrão no começo, compressão de gritos e volume no padrão das plataformas.
7. **Corte longo horizontal**: sessão inteira sem tempo morto, em 1920×1080, com miniatura do rosto do streamer.
8. **Gera textos** por plataforma no padrão dos canais de cortes (CAIXA ALTA com o nome do streamer), com créditos.
9. **Agenda e publica** nas contas conectadas, com limite diário, fuso horário, espera mínima depois da live, bloqueio
   de duplicidade e novas tentativas.
10. **Compara resultados** dos seus próprios vídeos, separando tendência de conclusão.
11. **Fábrica de Histórias** (vinda do Clipador Pro Mark 3): a IA escreve uma história de ficção em capítulos,
    com memória de personagens e fatos; uma voz neural narra (Kokoro e Piper no computador, Edge-TTS online como
    reserva); o Clipador monta o vídeo completo 16:9 com legenda karaokê e os cortes 9:16 de suspense, e exporta
    tudo para `Cortes prontos\Histórias` com o roteiro e o texto para postar.
12. **Marca d'água anti-roubo** (opcional): o seu @ fixo ou passeando pela tela nos cortes verticais.
13. **IA local sem complicação**: a aba Configurações → IA local mostra RAM, placa de vídeo e disco, recomenda o
    modelo do Ollama que cabe na máquina e baixa com um clique.
14. **Desligar o PC quando a fila terminar** (página Tarefas): vale uma vez, só desliga se tudo deu certo e avisa
    2 minutos antes; publicações agendadas não saem com o PC desligado.

## Instalar e usar

1. Execute `Clipador-Setup-<versão>.exe` (instalação por usuário, sem administrador).
2. Abra o **Clipador**. No primeiro acesso você cria o usuário administrador.
3. **Projetos** → criar um projeto → **Biblioteca** → adicionar vídeo → acompanhar as etapas →
   revisar os cortes no editor → aprovar → agendar ou exportar.

O programa já traz o motor (Python) e o FFmpeg embutidos: não precisa instalar mais nada.
Na primeira transcrição o modelo de fala (cerca de 1,6 GB) é baixado para a pasta de dados.

Guia completo do programa: [docs/desktop.md](docs/desktop.md). Cortes de live, passo a passo, com a pesquisa por
trás de cada escolha e os cuidados de direitos autorais: [docs/cortes-de-live.md](docs/cortes-de-live.md).

## Tudo dentro do programa

- O painel só abre na janela do Clipador. Um navegador comum que tente acessá-lo recebe uma página de aviso.
- Links para fora (vídeo de referência no YouTube, post publicado) abrem numa janela do próprio programa.
- **Única exceção:** autorizar uma conta (YouTube, Instagram, TikTok). Google, Meta e TikTok não permitem login
  dentro de janelas embutidas, então essa tela abre no navegador padrão e, ao concluir, o Clipador atualiza
  sozinho. É um passo por conta, não o uso do dia a dia.

## Configuração

As chaves ficam em **Configurações → Chaves e integrações**, dentro do programa. Nada é obrigatório para o
fluxo local (importar, cortar, editar e exportar).

| Para ligar | Onde conseguir |
|---|---|
| Pesquisa de referências | [docs/integracoes.md](docs/integracoes.md#1-pesquisa-de-referências--youtube-data-api-v3-chave-de-api) |
| Publicar no YouTube | [guia](docs/integracoes.md#2-youtube-shorts--publicação) |
| Publicar no Instagram | [guia](docs/integracoes.md#3-instagram-reels--publicação) |
| Publicar no TikTok | [guia e limitações](docs/integracoes.md#4-tiktok--publicação-leia-as-limitações) |
| IA com Claude | [guia](docs/integracoes.md#6-inteligência-artificial) |
| Clipes dos espectadores (Twitch) | [guia](docs/integracoes.md#8-clipes-dos-espectadores--twitch-api-helix) |

Sem nenhuma chave o programa continua funcionando: seleciona por sinais e heurísticas (ou IA local, se houver
[Ollama](https://ollama.com)), usa os perfis de edição padrão e exporta pacotes prontos para postar manualmente.

## Modos

- **Revisão**: os cortes ficam aguardando a sua aprovação; só depois são agendados.
- **Automático**: pesquisa, seleção, edição e agendamento sem aprovação individual, nas contas com
  “publicação automática” ligada e dentro das regras de cada conta.

O botão **Pausar automação** (no Painel e no ícone da bandeja) interrompe publicações e pesquisas periódicas na hora.

## Limites conhecidos

- Publicação real nas plataformas depende das suas credenciais; os protocolos foram testados com respostas
  simuladas, não contra as plataformas reais. Veja [docs/integracoes.md](docs/integracoes.md).
- TikTok: apps de uso pessoal não passam na auditoria, então o padrão é enviar para a caixa de entrada.
- Padrões visuais das referências são estimativas sobre a miniatura pública; retenção de terceiros não existe.
- A câmera segue o movimento, não “entende” a cena. Em jogos com a tela toda em movimento o programa escolhe um
  layout que preserva o centro e o HUD; ajuste no editor quando precisar.
- Modelos locais pequenos podem escrever títulos pouco fiéis. No modo Revisão você confere antes.
- Histórias: a primeira narração com Kokoro baixa cerca de 355 MB (Piper, 63 MB); Edge-TTS precisa de internet.
  Modelos locais pequenos (3B) escrevem histórias simples e às vezes não acertam a escolha dos cortes: aí o
  Clipador escolhe trechos espalhados pela história, sempre em frases completas.
- A marca d'água entra nos cortes verticais e nas histórias, não no corte longo horizontal.
- O instalador não é assinado digitalmente: em outro computador o Windows pode pedir confirmação para executar.
- Nenhum padrão ou métrica aqui garante visualizações: são hipóteses para testar.

## Para desenvolvedores

Requisitos: Windows 10/11, Python 3.11 ou 3.12, Node.js 22.12 ou mais novo, [uv](https://docs.astral.sh/uv/),
FFmpeg no `PATH` e o Microsoft Visual C++ Redistributable (x64) atualizado: pelo código-fonte a transcrição usa as
bibliotecas dele, e o script do instalador as copia para dentro do programa.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\instalar.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\iniciar.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1
```

O primeiro prepara o ambiente, o segundo abre o programa a partir do código-fonte e o terceiro gera
`desktop\dist\Clipador-Setup-<versão>.exe` e a pasta `desktop\dist\win-unpacked`.

```
backend/clipador/    motor: API local, fila, pipeline, mídia (FFmpeg), IA, pesquisa, publicação
frontend/            painel em React + TypeScript (Vite), mostrado dentro da janela do programa
desktop/             casca Electron: janela, bandeja, notificações, empacotamento
docs/                guia do programa, integrações e contrato técnico entre as partes
```

Decisões principais:

- **Electron + motor em Python**: o Electron cuida da janela e do Windows; toda a lógica fica no motor, que o
  programa inicia e encerra sozinho. O contrato entre as partes está em [docs/desktop-contrato.md](docs/desktop-contrato.md).
- **FFmpeg puro para renderizar**: um único comando por corte, sem passar quadros pelo Python.
- **SQLite como banco e como fila**: nada para instalar, e a fila sobrevive a reinícios.
- **Plano de edição em JSON**: a IA e as heurísticas só propõem; o renderizador executa o plano e o editor
  altera o mesmo plano.

Segurança: senha em Argon2id, sessão em cookie `HttpOnly`, tokens das contas cifrados em repouso, escritas só
da própria origem, upload validado com `ffprobe`, e o motor só responde à janela do programa (segredo novo a
cada abertura) e só em `127.0.0.1`.

Testes:

```powershell
cd backend; .\.venv\Scripts\python.exe -m pytest -q
```

```powershell
cd desktop; npm run smoke
```

O primeiro roda a suíte do motor (fila, processamento real de vídeo, autenticação, agendamento, duplicidade,
protocolo das três plataformas com respostas simuladas). O segundo abre o programa de verdade, sobe o motor e
confere painel, bandeja, notificações e o bloqueio de acesso de fora; depois de gerar o pacote,
`Clipador.exe --smoke` faz o mesmo no executável.

## Uso responsável

Use apenas vídeos seus ou que você tem autorização para usar, e respeite os termos de cada plataforma.
As fontes das legendas são de licença aberta (OFL/Apache), com os textos de licença em `backend/assets/fonts`.

## Origem dos recursos de histórias

A Fábrica de Histórias, as vozes neurais, a marca d'água, o desligamento ao fim da fila e a recomendação de
modelos do Ollama vieram do **Clipador Pro Mark 3**, de um amigo do projeto (um app Gradio que abria no navegador).
O código original está guardado sem mudanças em [referencias/clipador-pro-mark-3](referencias/clipador-pro-mark-3)
para consulta; o Clipador não o executa. Aqui esses recursos foram reescritos dentro do programa: fila de tarefas
com cancelar e repetir, painel próprio, exportação na pasta de cortes prontos e sem abrir navegador.
