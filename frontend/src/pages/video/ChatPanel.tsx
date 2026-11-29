// Chat da live anexado ao vídeo: vira sinal de seleção (picos de mensagens, risadas, spam de emote).
import { useRef } from "react";
import { api, type Video } from "../../api";
import { useConfirm } from "../../components/Feedback";
import { Icon } from "../../components/Icon";
import { Button, Notice } from "../../components/ui";
import { fmtClock, fmtNumber, fmtPercent } from "../../format";
import { useBusy } from "../../hooks/useBusy";

interface Props {
  video: Video;
  /** A análise já terminou: dá para refazer a seleção usando o chat. */
  canReselect: boolean;
  onChanged: () => void;
  onReselect: () => void;
}

export function ChatPanel({ video, canReselect, onChanged, onReselect }: Props) {
  const busy = useBusy();
  const confirm = useConfirm();
  const fileRef = useRef<HTMLInputElement>(null);
  const chat = video.summary.chat;

  const upload = (file: File | undefined) => {
    if (!file) return;
    void busy
      .run("chat-upload", () => api.uploadChat(video.id, file), "Chat anexado.")
      .then((done) => {
        if (fileRef.current) fileRef.current.value = "";
        if (done) onChanged();
      });
  };
  const remove = async () => {
    const ok = await confirm({
      title: "Remover chat",
      message: "A próxima seleção deste vídeo usa só o áudio, a imagem e a fala. Cortes já criados não mudam.",
      confirmLabel: "Remover",
      danger: true,
    });
    if (ok) void busy.run("chat-remove", () => api.deleteChat(video.id), "Chat removido.").then((done) => done && onChanged());
  };

  return (
    <details className="panel fold">
      <summary>
        <Icon name="chevron-right" size={14} className="fold-chevron" />
        <h2>Chat da live</h2>
        <span className="fold-note">
          {chat ? (
            <>
              <span className="mono">{fmtNumber(chat.mensagens)}</span> mensagens anexadas
            </>
          ) : (
            "Nenhum chat anexado"
          )}
        </span>
      </summary>
      <div className="fold-body stack chat-box">
        <p className="small muted">
          Os melhores cortes de live costumam estar onde o chat explode: risadas, “KKKK”, spam de emote. Com o chat anexado, esses picos entram na seleção junto com o áudio e a
          imagem. O Clipador não baixa nada das plataformas: exporte o chat da sua live com o TwitchDownloader, o chat-downloader ou o yt-dlp (live_chat.json), ou use um texto com
          [h:mm:ss] no começo de cada linha.
        </p>
        {chat ? (
          <>
            <p>
              <strong className="mono">{fmtNumber(chat.mensagens)}</strong> mensagens de “{chat.arquivo || "chat"}” ({chat.formato}), de{" "}
              <span className="mono">{fmtClock(chat.inicio)}</span> a <span className="mono">{fmtClock(chat.fim)}</span>
              {chat.cobertura != null && <>, cobrindo {fmtPercent(chat.cobertura)} da live</>}.
            </p>
            {chat.cobertura != null && chat.cobertura < 0.3 && (
              <Notice tone="warn">O chat cobre menos de 30% da live e não é usado na seleção. Confira se o arquivo é desta live.</Notice>
            )}
          </>
        ) : null}
        <input ref={fileRef} type="file" accept=".json,.jsonl,.txt,.log" hidden tabIndex={-1} aria-hidden="true" onChange={(e) => upload(e.target.files?.[0])} />
        <div className="row">
          <Button size="sm" icon="upload" busy={busy.is("chat-upload")} disabled={busy.any} onClick={() => fileRef.current?.click()}>
            {chat ? "Trocar arquivo do chat" : "Anexar chat da live"}
          </Button>
          {chat && (
            <Button size="sm" variant="danger" icon="trash" busy={busy.is("chat-remove")} onClick={remove}>
              Remover chat
            </Button>
          )}
          {chat && canReselect && (
            <Button size="sm" icon="refresh" onClick={onReselect}>
              Refazer a seleção com o chat
            </Button>
          )}
        </div>
      </div>
    </details>
  );
}
