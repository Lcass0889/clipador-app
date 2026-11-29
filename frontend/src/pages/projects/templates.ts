// Modelos de projeto: um clique preenche o formulário com a configuração recomendada para um tipo de live.
// "GTA 6 (cortes de live)" segue docs/playbook-gta6.md, seção 5A (números tirados de cortes reais conferidos).
import type { Prefs } from "../../api";

export interface ProjectTemplate {
  id: string;
  label: string;
  hint: string;
  game: string;
  niche: string;
  audience: string;
  tone: string;
  prefs: Partial<Prefs>;
  captions: { cap_style: string; cap_font: string; cap_highlight: string; cap_primary: string; cap_outline: string; cap_uppercase: "sim" | "nao" };
}

export const PROJECT_TEMPLATES: ProjectTemplate[] = [
  {
    id: "gta6",
    label: "GTA 6 (cortes de live)",
    hint: "Jogo GTA VI, cortes de 12 a 55 s (lance perto de 28 s; desabafo ou opinião pode ir até 55 s), câmera em cima ocupando 40% da tela (quando a câmera do streamer está marcada), legenda grande em MAIÚSCULAS com a palavra falada em amarelo, bipe nos primeiros 7 s e foco no que mais viralizou na 1ª semana: desabafos, acidentes e bugs absurdos, aparições e easter eggs, fail no último segundo.",
    game: "GTA VI",
    niche: "cortes de live de GTA 6",
    audience: "fãs brasileiros de GTA",
    tone: "zoeira, direto, CAIXA ALTA",
    prefs: {
      min_duration: 12,
      max_duration: 55,
      clips_per_hour: 8,
      priorities: ["reacao", "engracado", "fail", "historia"],
      themes:
        "streamer parando a gameplay para desabafar ou dar opinião forte (o que não gostou, bronca no chat), acidente, bug ou física absurda, aparição ou easter egg (personagem de outro GTA, sósia, Brasil no jogo), fail no último segundo, perrengue fora do jogo (perdeu o save, desligou o console), primeira vez de algo, expectativa vs realidade com o trailer, espanto com o realismo",
      avoid_words: ["cutscene sem reação", "final da história", "revelação da história", "TV do jogo sem reação", "rádio com música alta", "strip club", "nudez", "massacre de NPC"],
      // "auto": com a câmera do streamer marcada, o perfil do GTA VI já põe câmera em cima + jogo embaixo; sem câmera
      // marcada (ou live vertical) o layout é escolhido pelo vídeo em vez de forçar uma faixa de câmera vazia
      layout: "auto",
      cam_height: 0.4,
      edit_style: "cortes",
      title_style: "cortes",
      bleep: "start",
      publish_delay_hours: 0,
      glossary: [
        ["gta seis", "GTA 6"],
        ["gta 6", "GTA 6"],
        ["jeison", "Jason"],
        ["lúcia", "Lucia"],
        ["vice city", "Vice City"],
        ["leonida", "Leonida"],
      ],
    },
    captions: { cap_style: "bold_pop", cap_font: "Anton", cap_highlight: "#FFE45E", cap_primary: "#FFFFFF", cap_outline: "#000000", cap_uppercase: "sim" },
  },
];

/** Junta o glossário do modelo ao que o projeto já tem (o apelido do streamer, por exemplo, continua). */
export function mergeGlossary(current: [string, string][], extra: [string, string][]): [string, string][] {
  const seen = new Set(current.map(([a]) => a.trim().toLowerCase()));
  return [...current, ...extra.filter(([a]) => !seen.has(a.toLowerCase()))];
}
