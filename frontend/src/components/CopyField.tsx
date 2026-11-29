import { useToast } from "./Feedback";
import { Button } from "./ui";

/** Valor somente leitura com botão de copiar (URIs de redirecionamento, nomes de variáveis). */
export function CopyField({ label, value }: { label: string; value: string }) {
  const toast = useToast();
  return (
    <div className="field">
      <span className="field-label">{label}</span>
      <span className="copy-field">
        <input className="input mono copy-field-input" readOnly value={value} aria-label={label} title={value} onFocus={(e) => e.target.select()} />
        <Button
          size="sm"
          icon="copy"
          onClick={() => {
            navigator.clipboard?.writeText(value).then(
              () => toast.ok("Copiado."),
              () => toast.error("Não foi possível copiar. Selecione o texto e copie manualmente."),
            );
          }}
        >
          Copiar
        </Button>
      </span>
    </div>
  );
}
