// Abre a pasta onde o Clipador salva sozinho cada corte pronto (Vídeos\Clipador): vídeo, capa e texto para postar.
import { desktop, desktopError } from "../desktop";
import { useToast } from "./Feedback";
import { Button } from "./ui";

export function OpenReadyFolder({ size }: { size?: "sm" | "md" }) {
  const toast = useToast();
  if (!desktop) return null;
  const bridge = desktop;
  return (
    <Button
      icon="folder"
      size={size}
      title="Cada corte pronto é salvo sozinho em Vídeos\Clipador (ou em Cortes do Clipador, na sua pasta de usuário, quando o Windows protege Vídeos), com a capa e o texto para colar ao postar"
      onClick={() => void bridge.openPath("ready").catch((e) => toast.error(desktopError(e)))}
    >
      Cortes prontos
    </Button>
  );
}
