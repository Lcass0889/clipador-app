// Rascunho local do editor: o que o usuário está mexendo, comparado com o que está salvo no servidor.
import type { ClipFull, ClipMeta, ClipPatch, Plan } from "../../api";
import { isHorizontalClip, sameJson } from "../../format";

export interface Draft {
  start: number;
  end: number;
  title: string;
  kind: string;
  plan: Plan;
  meta: ClipMeta;
}

/**
 * Chaves do plano que o PATCH aceita. `crop_manual: false` sem `crop` e `layout_manual: false` sem `layout`
 * pedem ao servidor para recalcular o enquadramento automático (quem liga layout_manual é o servidor).
 */
const PLAN_KEYS = ["layout", "crop", "facecam", "captions", "words", "hook", "texts", "zooms", "sfx", "transitions", "silence", "audio", "brand", "fps", "cover_t", "crop_manual", "layout_manual", "nametag", "teaser", "cam_focus", "split"] as const;
const TOP_KEYS = ["start", "end", "title", "kind"] as const;

type Loose = Record<string, unknown>;

export function makeDraft(clip: Pick<ClipFull, "start" | "end" | "title" | "kind" | "plan" | "meta">): Draft {
  return structuredClone({ start: clip.start, end: clip.end, title: clip.title, kind: clip.kind, plan: clip.plan ?? {}, meta: clip.meta ?? {} });
}

export function isModified(draft: Draft, base: Draft): boolean {
  return !sameJson(draft, base);
}
export function rangeChanged(draft: Draft, base: Draft): boolean {
  return draft.start !== base.start || draft.end !== base.end;
}

/**
 * Monta o PATCH só com o que mudou. Importante: qualquer chave de `plan` enviada marca o corte como
 * "precisa renderizar de novo" e tira a aprovação, então chaves iguais às salvas nunca são enviadas.
 */
export function buildPatch(draft: Draft, base: Draft, opts: { keepWords?: boolean; resync?: boolean } = {}): ClipPatch | null {
  const patch: ClipPatch = {};
  if (draft.start !== base.start) patch.start = draft.start;
  if (draft.end !== base.end) patch.end = draft.end;
  if (draft.title !== base.title) patch.title = draft.title;
  if (draft.kind !== base.kind) patch.kind = draft.kind;

  const plan: Loose = {};
  for (const key of PLAN_KEYS) {
    if (!sameJson(draft.plan[key], base.plan[key])) plan[key] = draft.plan[key] ?? null;
  }
  if (opts.resync) {
    delete plan.words;
    patch.resync_captions = true;
  } else if (rangeChanged(draft, base)) {
    // ao mudar início/fim o servidor refaz as palavras pela transcrição, a menos que `words` vá junto
    if (opts.keepWords) plan.words = draft.plan.words ?? [];
    else delete plan.words;
  }
  if (Object.keys(plan).length > 0) patch.plan = plan as Partial<Plan>;
  if (!sameJson(draft.meta, base.meta)) patch.meta = draft.meta;
  return Object.keys(patch).length > 0 ? patch : null;
}

/**
 * Quando o servidor traz uma versão nova (render terminou, metadados gerados), atualiza no rascunho
 * só as partes que o usuário não alterou.
 */
export function rebase(draft: Draft, base: Draft, next: Draft): Draft {
  const out = structuredClone(draft) as Draft;
  const o = out as unknown as Loose;
  const d = draft as unknown as Loose;
  const b = base as unknown as Loose;
  const n = next as unknown as Loose;
  for (const key of TOP_KEYS) {
    if (sameJson(d[key], b[key])) o[key] = n[key];
  }
  if (sameJson(draft.meta, base.meta)) out.meta = structuredClone(next.meta);
  const dp = draft.plan as Loose;
  const bp = base.plan as Loose;
  const np = next.plan as Loose;
  const op = out.plan as Loose;
  for (const key of new Set([...Object.keys(np), ...Object.keys(dp)])) {
    if (sameJson(dp[key], bp[key])) {
      if (key in np) op[key] = structuredClone(np[key]);
      else delete op[key];
    }
  }
  return out;
}

export const clipLength = (draft: Draft) => Math.max(0, draft.end - draft.start);

/** Props comuns das abas do editor. */
export interface TabProps {
  clip: ClipFull;
  draft: Draft;
  base: Draft;
  setPlan: (changes: Partial<Plan>) => void;
  setDraft: (changes: Partial<Draft>) => void;
}

/** Faixa da câmera no layout câmera + jogo, em px de um quadro de 1920 (iguais a SPLIT_CAM_H/MIN/MAX do servidor). */
export const SPLIT_CAM_H = 768;
export const SPLIT_CAM_MIN = 520;
export const SPLIT_CAM_MAX = 960;

/** Corte longo horizontal (16:9): sem o limite de 3 minutos e sem os controles de enquadramento e legenda verticais. */
export const isHorizontal = (clip: Pick<ClipFull, "format" | "layout" | "plan">) => isHorizontalClip(clip);

export function rangeProblem(draft: Draft, videoDuration?: number, horizontal = false): string | null {
  const len = draft.end - draft.start;
  if (!Number.isFinite(len)) return "Informe o início e o fim em segundos.";
  if (draft.start < 0) return "O início não pode ser negativo.";
  if (len < 3) return "O corte precisa ter pelo menos 3 segundos.";
  if (len > 180 && !horizontal) return "O corte pode ter no máximo 3 minutos.";
  if (videoDuration && draft.end > videoDuration + 0.05) return "O fim passa do final do vídeo original.";
  return null;
}
