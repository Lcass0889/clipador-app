import { useState } from "react";
import { api, errorMessage, type ClipFull, type VariantInput } from "../../api";
import { Dialog } from "../../components/Dialog";
import { Button, Checkbox, CountedField, Field, Notice, NumberInput, RangeField, Select, TextInput } from "../../components/ui";
import { fmtPercent } from "../../format";
import { useMeta } from "../../hooks/context";

/** Cria outra versão do mesmo corte (abertura, legenda ou ritmo diferentes) para comparar. */
export function VariantDialog({ clip, onClose, onCreated }: { clip: ClipFull; onClose: () => void; onCreated: (created: ClipFull) => void }) {
  const meta = useMeta();
  const [label, setLabel] = useState("");
  const [style, setStyle] = useState("");
  const [font, setFont] = useState("");
  const [changeHook, setChangeHook] = useState(false);
  const [hook, setHook] = useState(clip.plan.hook?.text ?? "");
  const [changeIntensity, setChangeIntensity] = useState(false);
  const [intensity, setIntensity] = useState(clip.plan.intensity ?? 0.6);
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const hasDifference = !!style || !!font || changeHook || changeIntensity || Math.abs(offset) > 0.05;

  const submit = async () => {
    const body: VariantInput = { label: label.trim(), start_offset: offset };
    if (style) body.caption_style = style;
    if (font) body.caption_font = font;
    if (changeHook) body.hook_text = hook.trim();
    if (changeIntensity) body.intensity = intensity;
    setBusy(true);
    setError(null);
    try {
      onCreated(await api.createVariant(clip.id, body));
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  return (
    <Dialog
      title="Criar variação"
      onClose={onClose}
      locked={busy}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            Voltar
          </Button>
          <Button variant="primary" busy={busy} disabled={!hasDifference} onClick={submit}>
            Criar e renderizar
          </Button>
        </>
      }
    >
      <div className="stack">
        <p className="soft">
          A variação é outro corte do mesmo trecho, com pelo menos uma diferença, para você comparar resultados. Ela parte da versão salva deste corte, é renderizada em seguida e ganha títulos próprios. Limite de 5 variações por corte.
        </p>
        {error && <Notice tone="danger">{error}</Notice>}
        <Field label="Nome da variação (opcional)" hint="Em branco, o nome descreve as diferenças.">
          <TextInput value={label} onChange={setLabel} maxLength={80} placeholder="Ex.: gancho em pergunta" />
        </Field>
        <div className="grid-2">
          <Field label="Estilo de legenda">
            <Select value={style} onChange={setStyle}>
              <option value="">Manter o atual</option>
              {Object.entries(meta.caption_styles).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Fonte da legenda">
            <Select value={font} onChange={setFont}>
              <option value="">Manter a atual</option>
              {meta.fonts.map((f) => (
                <option key={f} value={f}>
                  {f}
                </option>
              ))}
            </Select>
          </Field>
        </div>
        <Checkbox label="Mudar o texto de gancho" checked={changeHook} onChange={setChangeHook} />
        {changeHook && <CountedField label="Novo gancho" value={hook} max={60} onChange={setHook} hint="Deixe em branco para uma versão sem gancho." />}
        <Checkbox label="Mudar o ritmo da edição" checked={changeIntensity} onChange={setChangeIntensity} hint="Refaz zooms, efeitos e encurtamento de pausas com outra intensidade." />
        {changeIntensity && (
          <RangeField label="Intensidade" value={intensity} min={0} max={1} step={0.05} onChange={setIntensity} format={(v) => `${fmtPercent(v)} (${v < 0.35 ? "calma" : v > 0.7 ? "agitada" : "equilibrada"})`} />
        )}
        <Field label="Deslocar o início (s)" hint="Negativo começa antes, positivo começa depois. Zero mantém a abertura.">
          <NumberInput value={offset} onChange={setOffset} min={-15} max={15} step={0.5} />
        </Field>
        {!hasDifference && <p className="small muted">Escolha pelo menos uma diferença para criar a variação.</p>}
      </div>
    </Dialog>
  );
}
