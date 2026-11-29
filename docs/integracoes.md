# Integrações: o que foi confirmado, o que cada uma exige e o que não é possível

Tudo aqui foi conferido nas documentações oficiais em **12/11/2026**. As regras mudam com frequência
(só em 2026 mudaram cota, bloqueio de uploads e versão da API da Meta): confira antes de depender de um detalhe.
Itens marcados como **não verificado** não estavam escritos em nenhuma página oficial.

As chaves são coladas dentro do programa, em **Configurações → Chaves e integrações**; os nomes entre
crases (como `CLIPADOR_YOUTUBE_API_KEY`) são os nomes dos campos naquela tela. Não é preciso editar arquivo
nem reiniciar: a mudança vale na hora.

Os URIs de redirecionamento abaixo assumem a porta padrão do programa (8000). Se você trocar a porta em
Configurações → Programa, troque também nos painéis das plataformas. O endereço exato aparece em **Contas**,
com um botão para copiar.

### Conectar em um clique (apps embutidos)

As plataformas só deixam publicar por um app registrado nelas. Para quem usa o programa não precisar criar
app nem colar chave, as chaves dos apps podem vir **dentro do instalador**, no arquivo
`backend/clipador/apps_integrados.env`: quem gera o `.exe` preenche uma vez (o passo a passo de cada app está
abaixo) e gera o instalador de novo. A partir daí, em **Contas → Conectar conta**, o login da plataforma abre
direto no navegador; a pessoa entra na conta, permite o acesso e a conta fica salva, com o acesso renovado
sozinho. Chaves gravadas em Configurações continuam valendo por cima das embutidas.

No Google, deixe a tela de consentimento **Em produção**: em teste, o acesso cai a cada 7 dias.

---

## 1. Pesquisa de referências — YouTube Data API v3 (chave de API)

| Item | Situação |
|---|---|
| Credencial | Chave de API simples (`CLIPADOR_YOUTUBE_API_KEY`), com a *YouTube Data API v3* ativada no projeto |
| Custo | Gratuito dentro da cota |
| Cota | `search.list`: 1 unidade em balde próprio de 100 chamadas/dia; demais métodos dividem 10.000 unidades/dia |
| Filtro de Shorts | **Não existe** na API. O Clipador usa `videoDuration=short` e descarta o que passa de 3 min; o formato vertical não é informado pela API |
| Dados usados | Título, descrição, tags, data, duração, visualizações, curtidas, comentários, inscritos (quando públicos), miniatura |
| Dados que **não existem** | Retenção, origem de tráfego, CTR e qualquer métrica privada de terceiros |

Como o Clipador respeita as [Políticas para Desenvolvedores](https://developers.google.com/youtube/terms/developer-policies):

- **não baixa vídeos** de terceiros, só metadados e estatísticas públicas;
- os dados guardados são **atualizados ou apagados em até 30 dias** (tarefa automática);
- cada referência mantém o **link para o YouTube**, mostrado como a fonte;
- “views/dia”, “relação com o canal” e “nota” são identificadas como **métricas calculadas pelo Clipador**;
- padrões visuais (legenda, layout) são **estimados sobre a miniatura pública**, só quando há modelo de visão, e a imagem não é armazenada.

Uma pesquisa de um jogo consome cerca de 3 a 5 chamadas de busca e 20 a 40 unidades das demais.

**Passo a passo:** Google Cloud Console → criar projeto → *APIs e serviços* → ativar **YouTube Data API v3** →
*Credenciais* → *Criar credenciais* → *Chave de API* → colar no campo `CLIPADOR_YOUTUBE_API_KEY`
(Configurações → Chaves e integrações → Pesquisa de referências).

---

## 2. YouTube Shorts — publicação

| Item | Situação confirmada |
|---|---|
| Conta | Qualquer canal do YouTube |
| Escopos | `youtube.upload`, `youtube.readonly`, `yt-analytics.readonly` |
| Short | Não há marcação via API: vídeo vertical ou quadrado de até 3 min é classificado como Short |
| Cota | `videos.insert`: 1 chamada no balde “Video Uploads”, padrão de **100 envios/dia** por projeto |
| Bloqueio de privados | **Removido em 02/11/2026**: uploads de projetos não auditados já não ficam presos como privados |
| Agendamento | `status.publishAt` existe (exige `privacyStatus=private`); o Clipador agenda por conta própria e publica na hora |
| Capa de Short | `thumbnails.set` passou a aceitar Shorts em 03/11/2026 (canal verificado); opcional, desligado por padrão |
| Métricas próprias | Contadores públicos + YouTube Analytics (`views`, `engagedViews`, `averageViewDuration`, `averageViewPercentage`, `shares`, `subscribersGained`), com atraso de 48–72 h |
| Aprovação do app | Para uso pessoal (até 100 usuários) **não é exigida verificação**; o Google mostra o aviso de “app não verificado” |
| Limitação | Com a tela de consentimento em **Testing**, o acesso expira em **7 dias** (o Clipador avisa e pede para reconectar). Publicar o app (*In production*) remove esse prazo |

**Passo a passo**

1. No mesmo projeto do Google Cloud, ative **YouTube Data API v3** e **YouTube Analytics API**.
2. *Tela de consentimento OAuth* → tipo *Externo* → adicione seu e-mail como usuário de teste (ou publique o app).
3. *Credenciais* → *ID do cliente OAuth* → tipo **Aplicativo da Web** → URI de redirecionamento autorizado:
   `http://localhost:8000/api/oauth/youtube/callback`
4. Em **Contas → YouTube Shorts → Configurar e conectar**, o assistente mostra estes passos, o endereço de
   retorno para copiar e os campos do ID e do segredo (`CLIPADOR_GOOGLE_CLIENT_ID` e
   `CLIPADOR_GOOGLE_CLIENT_SECRET`; também editáveis em Configurações → Chaves e integrações). Depois de salvar,
   **Abrir autorização no navegador**: a tela do Google abre no navegador padrão (a única etapa fora do programa,
   exigida pelo Google) e o resultado, conectado ou o erro devolvido pelo Google, aparece no próprio assistente.

O envio é retomável: se a conexão cair ou o programa reiniciar, continua do ponto em que parou e nunca cria dois vídeos.

---

## 3. Instagram Reels — publicação

| Item | Situação confirmada |
|---|---|
| Conta | Só **profissional** (Comercial ou Criador). Conta pessoal não é aceita pela API |
| Caminho usado | *Instagram API with Facebook Login* (host `graph.facebook.com`, versão v27.0): exige **Página do Facebook vinculada** |
| Por que esse caminho | É o único com envio de **arquivo local** documentado (`upload_type=resumable` + `rupload.facebook.com`). O caminho *Instagram Login* exige URL pública do vídeo |
| Permissões | `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`, `instagram_manage_insights` |
| App Review | **Não exigido** para publicar na própria conta: basta *Standard Access* com seu usuário tendo função no app |
| Limite | Lido em tempo real em `/content_publishing_limit` (a documentação cita 50 e 100 por 24 h) |
| Arquivo | MP4/MOV, H.264 ou HEVC, 23–60 qps, largura até 1920, 3 s a 15 min, até 300 MB, AAC até 48 kHz |
| Agendamento | **Não existe** na API; o Clipador agenda e publica na hora |
| Capa | `cover_url` exige URL pública; localmente é usado `thumb_offset` (quadro do próprio vídeo) |
| Métricas próprias | `views`, `reach`, `likes`, `comments`, `shares`, `saved`, `total_interactions`, `ig_reels_avg_watch_time` |
| Validade | Token de usuário de 60 dias; o Clipador renova quando possível e avisa antes de vencer |

**Não verificado:** se a Meta aceita `http://localhost` como redirecionamento neste fluxo. Em modo de
desenvolvimento costuma aceitar; se recusar, use **Colar um token de acesso** no passo “Autorizar a conta” do assistente (gere um token de
usuário com as permissões acima no *Graph API Explorer* do seu app).

**Passo a passo**

1. Converta a conta do Instagram para profissional e vincule-a a uma Página do Facebook.
2. [developers.facebook.com](https://developers.facebook.com) → criar app → caso de uso com Instagram/Facebook Login.
3. Em *Facebook Login → Configurações*, adicione `http://localhost:8000/api/oauth/instagram/callback`.
4. Em **Contas → Instagram Reels → Configurar e conectar**, cole *App ID* e *App Secret* no passo “Chaves do app”
   (`CLIPADOR_INSTAGRAM_APP_ID` / `CLIPADOR_INSTAGRAM_APP_SECRET`).
5. **Abrir autorização no navegador**. Todas as contas profissionais das suas Páginas aparecem.

Proteção contra duplicidade: se a confirmação da publicação se perder, o Clipador consulta o estado do envio
e **não publica de novo**; pede que você confira o perfil.

---

## 4. TikTok — publicação (leia as limitações)

| Item | Situação confirmada |
|---|---|
| API | Content Posting API (Direct Post e Upload para a caixa de entrada) |
| Escopos | `user.info.basic`, `video.upload`, `video.publish`, `video.list` |
| OAuth | App tipo **Desktop**, PKCE obrigatório (desafio em SHA-256 **hexadecimal**), redirecionamento em `localhost` permitido |
| **App não auditado** | Até 5 usuários por 24 h, a conta precisa estar **privada** e o post sai como **“somente eu”** |
| **Auditoria** | Exige app para público amplo. A documentação lista como **não aceitável** “uma ferramenta utilitária para enviar conteúdo às contas que você ou sua equipe gerenciam” |
| Privacidade | A plataforma exige que o usuário escolha a privacidade; **não é permitido valor padrão** |
| Agendamento | **Não existe** na API |
| Limites | Cerca de 15 posts/dia por conta (Direct Post); 5 envios pendentes na caixa de entrada por 24 h |
| Link do post | Só é devolvido para posts públicos |
| Métricas próprias | `view_count`, `like_count`, `comment_count`, `share_count` de vídeos públicos |

**Consequência prática:** para uso pessoal, a publicação pública 100 % automática no TikTok **normalmente não
está disponível**. O Clipador não finge o contrário e oferece três caminhos:

1. **Caixa de entrada (padrão):** envia o vídeo para o seu TikTok; você abre o app, toca na notificação e conclui
   (legenda e privacidade são definidas lá). O status fica “enviado à caixa de entrada”, não “publicado”.
2. **Direct Post:** publica direto; enquanto o app não for auditado sai como “somente eu” e exige conta privada.
3. **Exportação manual:** pacote com vídeo, capa e texto prontos.

**Não verificado:** se o modo caixa de entrada é isento da restrição de apps não auditados (a documentação não diz).

**Passo a passo:** [developers.tiktok.com](https://developers.tiktok.com) → criar app **Desktop** → adicionar
*Login Kit* e *Content Posting API* → registrar `http://localhost:8000/api/oauth/tiktok/callback` →
colar *Client key* e *Client secret* nos campos `CLIPADOR_TIKTOK_CLIENT_KEY` / `CLIPADOR_TIKTOK_CLIENT_SECRET`
(Configurações → Chaves e integrações).
Para testar sem revisão, use o modo *Sandbox* com a sua conta como conta de teste.

---

## 5. Importação por link

Aceita **links diretos para um arquivo de vídeo** (seu armazenamento, um servidor seu) e **caminhos locais**.
Links de páginas do YouTube, Twitch, TikTok, Instagram e similares são **recusados**: os termos dessas plataformas
não permitem baixar vídeos por ferramentas externas, e as APIs oficiais não oferecem download nem dos próprios
vídeos. Baixe o original pelo painel oficial (por exemplo, YouTube Studio) e envie por upload ou caminho local.

---

## 6. Inteligência artificial

| Provedor | Uso | Observação |
|---|---|---|
| Claude (API da Anthropic) | Seleção, títulos, classificação, visão | Requer `CLIPADOR_ANTHROPIC_API_KEY`. Modelo padrão `claude-opus-5-5`. Custo estimado e limitado por `CLIPADOR_MONTHLY_BUDGET_USD` |
| Ollama (local) | As mesmas tarefas, sem custo por uso | Modelos pequenos erram mais: podem escrever títulos menos fiéis. Revise antes de publicar |
| Nenhum | Heurísticas por áudio, movimento e palavras-chave | O painel avisa quando a seleção foi feita sem IA |

A transcrição (faster-whisper) e todo o processamento de vídeo rodam na sua máquina.

### Usar o Claude pelo painel

- **Testar chave** (Configurações → Chaves e integrações → Inteligência artificial): `POST /api/ai/test-key`.
  Uma chamada mínima com o modelo configurado (`effort: low`, até 256 tokens, pensamento adaptativo como nas
  outras chamadas). Testa a chave mesmo que o provedor escolhido seja o Ollama. Respostas: funcionou, chave
  inválida (401), sem crédito (“credit balance is too low”), sem permissão (403), modelo não encontrado (404),
  limite de requisições (429), Anthropic instável (5xx/529), sem conexão ou limite mensal do Clipador atingido.
  O custo entra em `usage_events` com a finalidade `teste_chave`. A chave nunca aparece na resposta.
- **Gasto do mês**: `GET /api/ai/status` devolve o gasto (soma de `usage_events` desde o dia 1, em UTC) e o
  limite `CLIPADOR_MONTHLY_BUDGET_USD`. Aparece em Configurações e no Painel; o limite é editado ali mesmo.
- **Refazer com IA**: `GET /api/videos/{id}/ai-redo` e `GET /api/clips/{id}/ai-texts` só estimam (nenhuma
  chamada à IA); o `POST` executa. A estimativa usa a tabela de preços embutida, o tamanho da transcrição e a
  média das últimas chamadas desta instalação por finalidade; o teto soma o máximo de cortes pedidos com
  folga de 40%. No vídeo, só cortes automáticos pendentes e sem publicação são substituídos. No corte, a IA
  reescreve título, gancho, descrição, legendas e hashtags; corte aprovado ou com publicação (agendada, em
  andamento ou feita) é recusado.

Medido com `claude-opus-5-5` (nov/2026, lives reais do felps na Twitch e da CNN Brasil no YouTube): teste da
chave US$ 0,0011; textos de um corte US$ 0,028–0,029 (estimativa US$ 0,022, teto US$ 0,035); seleção de uma
parte de 5,5 a 6,5 min com o texto do corte novo US$ 0,078–0,084 (estimativas US$ 0,20 e US$ 0,12, a segunda já
calibrada pelas chamadas anteriores).

---

## 7. Música e efeitos sonoros

- Efeitos sonoros são **sintetizados pelo próprio Clipador**: não há licença de terceiros envolvida.
- Música só entra se **você enviar** o arquivo e declarar a licença ou autorização. Não há biblioteca embutida.
- Lembrete do YouTube: Shorts com mais de 1 minuto e reivindicação de Content ID são bloqueados.

---

## 8. Clipes dos espectadores — Twitch (API Helix)

Lê os clipes que o público fez de uma VOD (início, duração e visualizações de cada um) e usa como sinal na seleção
dos cortes: clipes sobrepostos viram um momento só, que entra como candidato e tem até um terço das vagas
reservado. É o único sinal que mostra lances silenciosos (um clutch sem grito) que o áudio e a fala não revelam.
Nenhum vídeo é baixado da Twitch.

1. Em [dev.twitch.tv/console](https://dev.twitch.tv/console), **Aplicativos → Registrar seu aplicativo**
   (categoria "Application Integration"; a URL de redirecionamento pode ser `http://localhost`, ela não é usada).
2. Copie o **ID do cliente** para `CLIPADOR_TWITCH_CLIENT_ID` e gere uma **nova chave secreta** para
   `CLIPADOR_TWITCH_CLIENT_SECRET`.
3. Na página do vídeo, painel **Clipes dos espectadores (Twitch)**, cole o link da VOD (`twitch.tv/videos/…`) e,
   se o arquivo é só um pedaço da live, o ponto da VOD em que ele começa.

Como funciona: um token de aplicativo (*client credentials*, sem conta de usuário) chama `GET /helix/videos` para
achar o canal e a data da VOD e `GET /helix/clips` (até 500 clipes, os mais vistos primeiro, feitos até 60 dias
depois da live), ficando só os que têm `video_id` desta VOD e `vod_offset` preenchido.

Limitações:

- A VOD precisa existir: a Twitch apaga transmissões passadas depois de um prazo (pelo que a Twitch informa, 7 dias
  para a maioria dos canais e 60 para parceiros; **não verificado** nesta data). Clipes feitos antes de a VOD
  existir não trazem `vod_offset` e ficam de fora.
- **Testado só com respostas simuladas** da API, não contra a Twitch real.
- Ideia adaptada do OpenShorts (licença MIT); ver `backend/THIRD_PARTY_NOTICES.md`.
