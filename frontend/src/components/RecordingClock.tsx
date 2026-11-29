// Relógio da gravação em andamento. Só este pedaço redesenha a cada 0,5 s (P6).
import type { RecordingState } from "../desktop";
import { fmtClock } from "../format";
import { useElapsed } from "../hooks/useRecorder";

export function RecordingClock({ state, receivedAt }: { state: RecordingState; receivedAt: number }) {
  return <>{fmtClock(useElapsed(state, receivedAt))}</>;
}
