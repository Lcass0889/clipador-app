// Corte longo horizontal (16:9) para o YouTube: uma sessão inteira da live, com o tempo morto removido.
import { useState } from "react";
import { api, errorMessage, type ClipFull, type LongCutSession, type Video } from "../../api";
import { Dialog } from "../../components/Dialog";
import { Button, Checkbox, CountedField, Field, Help, Notice, NumberInput, TextInput } from "../../components/ui";
import { fmtClock, parseClock } from "../../format";

// limites do servidor (longform.MIN_LONG_S e MAX_LONG_S)
const MIN_LENGTH = 60;
const MAX_LENGTH = 4 * 3600;
const THUMB_WORDS = { min: 3, max: 6 };

interface TimeValue {
  text: string;
  /** Segundos exatos; null quando o texto não é um tempo válido. */
  value: number | null;
}
const at = (seconds: number): TimeValue => ({ text: fmtClock(seconds), value: seconds });
const countWords = (text: string) => text.trim().split(/\s+/).filter(Boolean).length;

interface Props {
  video: Video;
  /** Posição do player da página quando a janela abriu (0 se o vídeo não foi tocado). */
  playerTime: number;
  onClose: () => void;
  onCreated: (clip: ClipFull, render: boolean) => void;
}

export function LongCutDialog({ video, playerTime, onClose, onCreated }: Props) {
  const duration = video.duration;
  const [start, setStart] = useState<TimeValue>(at(0));
  const [end, setEnd] = useState<TimeValue>(at(duration));
  const [title, setTitle] = useState("");
  const [thumb, setThumb] = useState("");
  const [removeDead, setRemoveDead] = useState(true);
  const [minDead, setMinDead] = useState(6);
  const [render, setRender] = useState(true);
  const [sessions, setSessions] = useState<LongCutSession[] | null>(null);
  const [suggestNotice, setSuggestNotice] = useState("");
  const [suggesting, setSuggesting] = useState(false);
  const [suggestError, setSuggestError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // duração ainda desconhecida (0): não limita, o servidor confere o fim do vídeo
  const clampT = (t: number) => (duration > 0 ? Math.min(t, duration) : t);
  const type = (set: (v: TimeValue) => void) => (text: string) => {
    const value = parseClock(text);
    set({ text, value: value == null ? null : clampT(value) });
  };
  const pick = (a: number, b: number) => {
    setStart(at(a));
    setEnd(at(clampT(b)));
  };
  const length = start.value != null && end.value != null ? end.value - start.value : null;
  const problem =
    start.value == null || end.value == null
      ? "Escreva o início e o fim como 12:34 ou 1:02:03."
      : length! <= 0
        ? "O fim precisa vir depois do início."
        : length! < MIN_LENGTH
          ? "Um corte longo precisa ter pelo menos 1 minuto. Para trechos curtos, use o corte manual."
          : length! > MAX_LENGTH
            ? "Um corte longo pode ter no máximo 4 horas. Divida em partes."
            : null;
  const thumbWords = countWords(thumb);
  const thumbOff = thumbWords > 0 && (thumbWords < THUMB_WORDS.min || thumbWords > THUMB_WORDS.max);

  const suggest = async () => {
    setSuggesting(true);
    setSuggestError(null);
    try {
      const found = await api.suggestLongCuts(video.id);
      setSessions(found.sessions);
      setSuggestNotice(found.notice);
    } catch (e) {
      setSuggestError(errorMessage(e));
    } finally {
      setSuggesting(false);
    }
  };
  const submit = async () => {
    if (problem || start.value == null || end.value == null) return;
    setBusy(true);
    setError(null);
    try {
      const clip = await api.createLongCut(video.id, {
        start: start.value,
        end: end.value,
        title: title.trim(),
        remove_dead: removeDead,
        min_dead_s: minDead,
        render,
        thumb_text: thumb.trim(),
      });
      onCreated(clip, render);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  return (
    <Dialog
      title="Criar corte longo"
      size="lg"
      onClose={onClose}
      locked={busy}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            Voltar
          </Button>
          <Button variant="primary" busy={busy} disabled={problem != null} onClick={submit}>
            Criar corte longo
          </Button>
        </>
      }
    >
      <div className="long-cut">
        {error && <Notice tone="danger">{error}</Notice>}
        <Help>
          Vídeo horizontal 16:9 para o YouTube, com o quadro da live como foi transmitido: overlay e câmera no lugar, sem legenda gravada nem efeitos. Os canais de cortes publicam
          sessões inteiras, em geral de 10 a 60 minutos, na ordem em que aconteceram.
        </Help>

        <section className="form-section">
          <h3>Trecho</h3>
          <div className="grid-3">
            <Field label="Início" hint={start.value == null ? <span className="text-danger">Use 12:34 ou 1:02:03.</span> : "Minutos:segundos ou horas:minutos:segundos."}>
              <TextInput className="mono" value={start.text} onChange={type(setStart)} placeholder="0:00" aria-invalid={start.value == null || undefined} />
            </Field>
            <Field label="Fim" hint={end.value == null ? <span className="text-danger">Use 12:34 ou 1:02:03.</span> : `O vídeo tem ${fmtClock(duration)}.`}>
              <TextInput className="mono" value={end.text} onChange={type(setEnd)} placeholder={fmtClock(duration)} aria-invalid={end.value == null || undefined} />
            </Field>
            <Field label="Duração" hint={problem ? <span className="text-danger">{problem}</span> : removeDead ? "Antes de tirar o tempo morto." : undefined}>
              <input className="input input-num duration-out mono" readOnly value={length != null && length > 0 ? fmtClock(length) : "—"} aria-label="Duração do corte longo" />
            </Field>
          </div>
          <div className="row">
            <Button size="sm" onClick={() => pick(0, duration)}>
              Vídeo inteiro
            </Button>
            {playerTime > 0 && (
              <>
                <Button size="sm" onClick={() => setStart(at(Math.min(playerTime, duration)))}>
                  Início em {fmtClock(playerTime)} (posição do vídeo)
                </Button>
                <Button size="sm" onClick={() => setEnd(at(Math.min(playerTime, duration)))}>
                  Fim em {fmtClock(playerTime)} (posição do vídeo)
                </Button>
              </>
            )}
            <Button size="sm" icon="spark" busy={suggesting} onClick={suggest}>
              Sugerir trechos
            </Button>
          </div>
          {suggestError && <Notice tone="danger">{suggestError}</Notice>}
          {sessions != null &&
            (sessions.length === 0 ? (
              <p className="empty-inline">Nenhum trecho sugerido para este vídeo. Escolha o início e o fim acima.</p>
            ) : (
              <div className="stack-sm">
                <p className="small muted">
                  {suggestNotice || "Trechos que o Clipador encontrou na live, separados pelas pausas longas."} Escolha um para preencher o início e o fim.
                </p>
                <ul className="list long-cut-sessions">
                  {sessions.map((s, i) => {
                    const chosen = start.value === s.start && end.value === clampT(s.end);
                    const name = s.title || s.label || `Trecho ${i + 1}`;
                    // o rótulo do servidor já traz os tempos ("Sessão 1: 0:00 a 12:34 (13 min)")
                    const times = `${fmtClock(s.start)} a ${fmtClock(s.end)} (${fmtClock(s.end - s.start)})`;
                    const detail = s.title && s.label ? s.label : s.label ? "" : times;
                    const kept = s.kept != null && s.kept > 0 && s.kept < s.end - s.start ? `${fmtClock(s.kept)} sem o tempo morto` : "";
                    return (
                      <li key={`${s.start}-${s.end}`} className="row-between">
                        <div className="stack-sm grow">
                          <span className="strong break">{name}</span>
                          {(detail || kept) && <span className="small muted mono">{[detail, kept].filter(Boolean).join("; ")}</span>}
                          {s.preview && <span className="small soft break">“{s.preview}…”</span>}
                          {s.reason && <span className="small soft">{s.reason}</span>}
                        </div>
                        <Button
                          size="sm"
                          variant={chosen ? "primary" : "default"}
                          icon={chosen ? "check" : undefined}
                          aria-pressed={chosen}
                          onClick={() => {
                            pick(s.start, s.end);
                            if (!title.trim() && s.title) setTitle(s.title);
                          }}
                        >
                          {chosen ? "Escolhido" : "Usar este trecho"}
                        </Button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            ))}
        </section>

        <section className="form-section">
          <h3>Tempo morto</h3>
          <Checkbox
            label="Remover tempo morto (sem fala e parado)"
            hint="Tira os trechos em que ninguém fala e a imagem quase não muda, como fila, tela de carregamento e ausência do streamer. O resto continua na ordem."
            checked={removeDead}
            onChange={setRemoveDead}
          />
          {removeDead && (
            <div className="grid-2">
              <Field label="Tempo morto mínimo (s)" hint="Só sai o trecho parado que durar pelo menos isso. De 3 a 60 s.">
                <NumberInput value={minDead} onChange={(v) => setMinDead(Math.round(v))} min={3} max={60} />
              </Field>
            </div>
          )}
        </section>

        <section className="form-section">
          <h3>YouTube</h3>
          <CountedField
            label="Título"
            value={title}
            onChange={setTitle}
            max={100}
            hint="Título do vídeo no YouTube. Nos canais de cortes ele vem em caixa alta, com o nome do streamer e o assunto do trecho."
          />
          <Field
            label="Texto da miniatura"
            hint={
              <span className={thumbOff ? "text-danger" : undefined}>
                {thumbWords === 0
                  ? "De 3 a 6 palavras em letras grandes, que completam o título sem repeti-lo. Em branco, o Clipador usa uma frase dita perto do momento da capa."
                  : `${thumbWords === 1 ? "1 palavra" : `${thumbWords} palavras`}. O ideal é de 3 a 6, em letras grandes, completando o título sem repeti-lo; passando de 6, o resto é cortado.`}
              </span>
            }
          >
            <TextInput value={thumb} onChange={setThumb} maxLength={60} aria-invalid={thumbOff || undefined} />
          </Field>
        </section>
        <section className="form-section">
          <Checkbox
            label="Renderizar agora"
            hint="Um corte longo leva bem mais tempo para renderizar que um corte curto. Desmarcado, ele fica como candidato e você renderiza depois, pelo editor."
            checked={render}
            onChange={setRender}
          />
        </section>
      </div>
    </Dialog>
  );
}
