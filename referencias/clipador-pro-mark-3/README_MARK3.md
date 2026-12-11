# Clipador Pro Mark 3.0 — Ultimate Production Edition

Guia de instalação e uso rápido para Windows 10 e Windows 11.

## 1. Instalação
1. Extraia a pasta `Clipador-Pro-Mark-3` para um caminho curto sem acentos (ex.: `C:\Clipador-Pro-Mark-3`).
2. Dê duplo clique em **`instalar.bat`**.
3. O instalador irá:
   - Configurar o ambiente Python isolado (ou Python 3.11.9 portátil) e validar todos os pacotes de `requirements.txt`.
   - Baixar e validar **FFmpeg/FFprobe**, **yt-dlp**, **Deno** e **Ollama** dentro de `bin/` com HTTPS verificado.
   - Detectar seu hardware (CPU, RAM, GPU NVIDIA/AMD/Intel, VRAM, espaço em disco) e perguntar antes de baixar os modelos Ollama recomendados.
   - Criar o atalho **Clipador Pro Mark 3** na Área de Trabalho.

## 2. Como Executar
- Dê duplo clique em **`iniciar.bat`** (ou no atalho da Área de Trabalho).
- A interface abrirá em `http://127.0.0.1:7866` (acesso restrito à sua máquina local).

## 3. Módulos Disponíveis
- **Aba 1 — Clippador Automático**:
  - Suporta YouTube (vídeos, playlists, canais) e vídeos locais na pasta `Videos_Locais/`.
  - **Modo Revisão (Novo)**: clique em *Analisar e Revisar Cortes* para aprovar, desmarcar ou ajustar horários na tabela antes de exportar.
  - **Linha Paralela**: pré-baixa o próximo vídeo do YouTube enquanto processa o atual.
- **Aba 2 — Fábrica Dark Stories**:
  - Gera histórias fictícias originais (inspiradas em relatos) com **Memória Narrativa** entre capítulos, controle de duração por WPM e verificação de áudio real.
  - **Voz Neural Local (Offline)**: Kokoro-ONNX (Dora Feminina, Alex e Santa Masculinas) e Piper-TTS (Faber, Cadu, Jeff), além de Edge-TTS online como opção secundária.
  - Coloque vídeos de gameplay/ASMR na pasta `Fundos_Dark/` (resoluções variadas são normalizadas automaticamente).
- **Aba 3 — Agendamento & Publicação**: tabela CSV em `Agendamentos/Calendario_Publicacoes.csv` e atalhos para YouTube Studio, TikTok Studio e Meta Business.
- **Aba 4 — Hardware, Modelos & IA**: inspeção de hardware, seleção manual de modelos Ollama/Whisper e download seguro com confirmação de tamanho.
- **Aba 5 — Histórico, Tarefas & Logs**: acompanhamento de tarefas ativas, histórico detalhado e logs em `logs/clipador_mark3.log`.
