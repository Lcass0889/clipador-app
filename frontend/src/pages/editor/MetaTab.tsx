// Aba "Textos por plataforma": título, descrição, legendas do post e hashtags.
import type { ClipMeta } from "../../api";
import { PlatformName } from "../../components/status";
import { Button, CountedField, HashtagField, Notice } from "../../components/ui";
import { useMeta } from "../../hooks/context";
import type { TabProps } from "./draft";

// Limites aplicados pelo servidor ao salvar (iguais ou mais curtos que os das plataformas).
const LIMITS = {
  youtube: { title: 100, description: 4500, hashtags: 5 },
  instagram: { caption: 2000, hashtags: 8 },
  tiktok: { caption: 2000, hashtags: 6 },
  cover: 40,
};

interface Props extends TabProps {
  onRegenerate: () => void;
  busyRegenerate: boolean;
  rendering: boolean;
}

export function MetaTab({ clip, draft, setDraft, onRegenerate, busyRegenerate, rendering }: Props) {
  const meta = useMeta();
  const m: ClipMeta = draft.meta ?? {};
  const yt = m.youtube ?? {};
  const ig = m.instagram ?? {};
  const tk = m.tiktok ?? {};
  const set = (changes: Partial<ClipMeta>) => setDraft({ meta: { ...m, ...changes } });
  const generated = !!clip.meta?.youtube;

  return (
    <div className="stack-lg">
      <div className="row-between">
        <p className="small soft">{m.source ? `Origem dos textos: ${m.source}.` : "Os textos são gerados no primeiro render, a partir do que acontece no trecho."}</p>
        <Button size="sm" icon="refresh" busy={busyRegenerate} disabled={rendering} onClick={onRegenerate}>
          Gerar de novo
        </Button>
      </div>
      {!generated && <Notice tone="info">Ainda não há textos gerados. Você pode escrever os seus abaixo ou renderizar o corte para o Clipador sugerir.</Notice>}

      <section className="stack-sm">
        <h3>
          <PlatformName platform="youtube" name={meta.platforms.youtube} />
        </h3>
        <CountedField label="Título" value={yt.title ?? ""} max={LIMITS.youtube.title} onChange={(v) => set({ youtube: { ...yt, title: v } })} />
        <CountedField label="Descrição" value={yt.description ?? ""} max={LIMITS.youtube.description} multiline rows={3} onChange={(v) => set({ youtube: { ...yt, description: v } })} />
        <HashtagField label="Hashtags" value={yt.hashtags ?? []} max={LIMITS.youtube.hashtags} onChange={(v) => set({ youtube: { ...yt, hashtags: v } })} />
        <p className="small muted">{meta.specs.youtube?.note}</p>
      </section>

      <section className="stack-sm">
        <h3>
          <PlatformName platform="instagram" name={meta.platforms.instagram} />
        </h3>
        <CountedField label="Legenda do post" value={ig.caption ?? ""} max={LIMITS.instagram.caption} multiline rows={3} onChange={(v) => set({ instagram: { ...ig, caption: v } })} />
        <HashtagField label="Hashtags" value={ig.hashtags ?? []} max={LIMITS.instagram.hashtags} onChange={(v) => set({ instagram: { ...ig, hashtags: v } })} />
        <p className="small muted">{meta.specs.instagram?.note}</p>
      </section>

      <section className="stack-sm">
        <h3>
          <PlatformName platform="tiktok" name={meta.platforms.tiktok} />
        </h3>
        <CountedField label="Legenda do post" value={tk.caption ?? ""} max={LIMITS.tiktok.caption} multiline rows={3} onChange={(v) => set({ tiktok: { ...tk, caption: v } })} />
        <HashtagField label="Hashtags" value={tk.hashtags ?? []} max={LIMITS.tiktok.hashtags} onChange={(v) => set({ tiktok: { ...tk, hashtags: v } })} />
        <p className="small muted">{meta.specs.tiktok?.note} No modo caixa de entrada, a legenda é definida por você no app do TikTok.</p>
      </section>

      <section className="stack-sm">
        <h3>Capa</h3>
        <CountedField label="Texto da capa" value={m.cover_text ?? ""} max={LIMITS.cover} onChange={(v) => set({ cover_text: v })} hint="Sugestão curta para usar na capa. O Clipador não escreve esse texto na imagem." />
      </section>

      <p className="small muted">Menções a outras redes sociais são removidas das hashtags ao salvar. Editar estes textos não exige novo render.</p>
    </div>
  );
}
