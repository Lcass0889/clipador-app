// Clipes que os espectadores fizeram da VOD na Twitch: viram sinal de seleção (ideia do OpenShorts, MIT).
// Só dados públicos dos clipes (início, duração, visualizações) pela API Helix; nenhum vídeo é baixado.
import { useState } from "react";
import { api, type Video } from "../../api";
import { useConfirm } from "../../components/Feedback";
import { Icon } from "../../components/Icon";
import { Button, Field, Notice, TextInput } from "../../components/ui";
import { fmtClock, fmtNumber, parseClock } from "../../format";
import { useBusy } from "../../hooks/useBusy";

interface Props {
  video: Video;
  /** A análise já terminou: dá para refazer a seleção usando os clipes. */
  canReselect: boolean;
  onChanged: () => void;
  onReselect: () => void;
}

const isTwitchVod = (url: string) => /twitch\.tv\/(?:[^/]+\/)?(?:videos?|v)\/\d+/i.test(url);

export function TwitchClipsPanel({ video, canReselect, onChanged, onReselect }: Props) {
  const busy = useBusy();
  const confirm = useConfirm();
  const tw = video.summary.twitch;
  const [url, setUrl] = useState(() => (tw?.vod_id ? `https://www.twitch.tv/videos/${tw.vod_id}` : isTwitchVod(video.source_url) ? video.source_url : ""));
  const [offset, setOffset] = useState(() => fmtClock(tw?.inicio_no_vod ?? 0));
  const offsetSeconds = parseClock(offset);

  const fetchClips = () => {
    if (offsetSeconds == null) return;
    void busy.run("twitch-fetch", () => api.fetchTwitchClips(video.id, url.trim(), offsetSeconds), "Clipes dos espectadores carregados.").then((done) => done && onChanged());
  };
  const remove = async () => {
    const ok = await confirm({
      title: "Remover clipes dos espectadores",
      message: "A próxima seleção deste vídeo deixa de usar os clipes da Twitch. Cortes já criados não mudam.",
      confirmLabel: "Remover",
      danger: true,
    });
    if (ok) void busy.run("twitch-remove", () => api.deleteTwitchClips(video.id), "Clipes removidos.").then((done) => done && onChanged());
  };

  return (
    <details className="panel fold">
      <summary>
        <Icon name="chevron-right" size={14} className="fold-chevron" />
        <h2>Clipes dos espectadores (Twitch)</h2>
        <span className="fold-note">
          {tw ? (
            <>
              <span className="mono">{fmtNumber(tw.momentos)}</span> {tw.momentos === 1 ? "momento clipado" : "momentos clipados"}
            </>
          ) : (
            "Nenhum clipe carregado"
          )}
        </span>
      </summary>
      <div className="fold-body stack chat-box">
        <p className="small muted">
          Os clipes que o público fez da live mostram o que ele achou bom, inclusive lances silenciosos que o áudio e a fala não revelam. Cole o link da VOD: o Clipador lê só o início, a
          duração e as visualizações de cada clipe e reserva até um terço dos cortes para os momentos mais clipados. Precisa do app da Twitch em Configurações → Chaves e integrações.
        </p>
        {tw && (
          <p>
            <strong className="mono">{fmtNumber(tw.clipes)}</strong> de {fmtNumber(tw.clipes_na_vod)} clipes da VOD caem neste vídeo
            {tw.canal && <> (canal {tw.canal})</>}, somando <span className="mono">{fmtNumber(tw.visualizacoes)}</span> visualizações em{" "}
            {fmtNumber(tw.momentos)} {tw.momentos === 1 ? "momento" : "momentos"}.
          </p>
        )}
        {tw && tw.clipes === 0 && (
          <Notice tone="warn">Nenhum clipe da VOD cai dentro deste vídeo. Confira o link e em que ponto da VOD este arquivo começa.</Notice>
        )}
        <div className="grid-2">
          <Field label="Link da VOD" hint="twitch.tv/videos/…">
            <TextInput value={url} onChange={setUrl} placeholder="https://www.twitch.tv/videos/1234567890" spellCheck={false} />
          </Field>
          <Field label="Este vídeo começa em" hint="Ponto da VOD (h:mm:ss); 0:00 se é a live inteira.">
            <TextInput value={offset} onChange={setOffset} className="mono" aria-invalid={offsetSeconds == null || undefined} />
          </Field>
        </div>
        <div className="row">
          <Button size="sm" icon="download" busy={busy.is("twitch-fetch")} disabled={busy.any || !url.trim() || offsetSeconds == null} onClick={fetchClips}>
            {tw ? "Buscar de novo" : "Buscar clipes da VOD"}
          </Button>
          {tw && (
            <Button size="sm" variant="danger" icon="trash" busy={busy.is("twitch-remove")} onClick={remove}>
              Remover
            </Button>
          )}
          {tw && tw.clipes > 0 && canReselect && (
            <Button size="sm" icon="refresh" onClick={onReselect}>
              Refazer a seleção com os clipes
            </Button>
          )}
        </div>
      </div>
    </details>
  );
}
