// Marcar e rotular de uma vez (playbook GTA 6, 5B item 6): cada botão marca o momento agora (1 min antes e 20 s
// depois, o mesmo do F8) já com o rótulo. O rótulo vai para a marca e chega ao Claude como dica do lance.
import { Button, Kbd } from "../../components/ui";
import type { RecordingState } from "../../desktop";

/** Os botões rápidos; `shortcut` é o nome do atalho global no programa (F9, F10), quando existe. */
export const QUICK_LABELS: { text: string; shortcut?: "bug" | "police"; key?: string }[] = [
  { text: "Primeira vez" },
  { text: "Bug", shortcut: "bug", key: "F9" },
  { text: "Polícia", shortcut: "police", key: "F10" },
  { text: "Reação" },
  { text: "Engraçado" },
  // os dois tipos que mais viralizaram na 1ª semana do GTA 6 (playbook, seção 0): o streamer parando a gameplay para
  // desabafar ou opinar, e a aparição/easter egg (personagem de outro GTA, sósia, o Brasil dentro do jogo)
  { text: "Desabafo" },
  { text: "Aparição" },
];

/** As teclas com rótulo que o Windows registrou de verdade (versões antigas do programa não mandam). */
export function labelKeys(state: RecordingState): Record<string, string | null> {
  return { bug: state.shortcuts?.bug ?? null, police: state.shortcuts?.police ?? null };
}

export function QuickLabelButtons({
  state,
  canMark,
  busyLabel,
  disabled,
  onMark,
}: {
  state: RecordingState;
  canMark: boolean;
  busyLabel: string | null;
  disabled: boolean;
  onMark: (label: string) => void;
}) {
  const keys = labelKeys(state);
  return (
    <div className="stack" style={{ gap: "var(--space-2)" }}>
      <span className="field-label">Marcar e dizer o que foi</span>
      <span className="small muted">
        Um clique marca o momento agora (1 min antes e 20 s depois), igual ao F8, e já conta à IA o que aconteceu.
      </span>
      <div
        role="group"
        aria-label="Marcar o momento e dizer o que foi"
        style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))", gap: "var(--space-2)" }}
      >
        {QUICK_LABELS.map((q) => {
          const key = q.shortcut ? keys[q.shortcut] : null;
          return (
            <Button
              key={q.text}
              busy={busyLabel === q.text}
              disabled={!canMark || disabled}
              title={`Marca o momento agora (1 min antes e 20 s depois) com o rótulo “${q.text}”${key ? ` (${key})` : ""}`}
              onClick={() => onMark(q.text)}
              style={{ minHeight: 48, justifyContent: "center", fontSize: "var(--text-md, 1rem)", fontWeight: 600 }}
            >
              {q.text}
              {key && <Kbd>{key}</Kbd>}
            </Button>
          );
        })}
      </div>
    </div>
  );
}
