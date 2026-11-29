// Estado do gravador de live do programa (desktop/src/recorder.js), sempre atualizado: o processo principal
// avisa a cada mudança. O relógio que corre entre um aviso e outro fica em useElapsed, usado só por quem mostra
// o tempo (RecordingClock): assim a tela inteira não redesenha duas vezes por segundo durante a live (P6).
import { useEffect, useState } from "react";
import { desktop, type RecordingState } from "../desktop";

const IDLE: RecordingState = { status: "idle", shortcut: null, last: null };

export function useRecorder() {
  const [state, setState] = useState<RecordingState>(IDLE);
  const [receivedAt, setReceivedAt] = useState(() => Date.now());
  useEffect(() => {
    if (!desktop) return;
    const apply = (s: RecordingState) => {
      setState(s);
      setReceivedAt(Date.now());
    };
    desktop.getRecording().then(apply, () => undefined);
    return desktop.onRecording(apply);
  }, []);
  return { state, receivedAt };
}

/** Tempo gravado agora: o do último aviso mais o que passou desde ele (atualiza a cada 0,5 s). */
export function useElapsed(state: RecordingState, receivedAt: number) {
  const [now, setNow] = useState(() => Date.now());
  // reconectando a sessão continua viva: o relógio da live segue correndo
  const running = state.status === "recording" || state.status === "reconnecting";
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(timer);
  }, [running]);
  return (state.elapsed ?? 0) + (running ? Math.max(0, now - receivedAt) / 1000 : 0);
}

/** Teclas de marcar registradas de verdade (o formato antigo só trazia `shortcut`, a do F8). */
export function shortcutsOf(state: RecordingState) {
  return state.shortcuts ?? { mark: state.shortcut ?? null, short: null, long: null, undo: null };
}
