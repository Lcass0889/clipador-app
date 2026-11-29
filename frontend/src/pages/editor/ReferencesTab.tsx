// Aba "Referências usadas": de onde veio cada decisão de edição deste corte.
import { Fragment } from "react";
import { Link } from "react-router-dom";
import { Badge, Help } from "../../components/ui";
import { fmtDateTime, fmtNumber, plural } from "../../format";
import type { TabProps } from "./draft";

export function ReferencesTab({ clip, draft }: TabProps) {
  const refs = draft.plan.references ?? null;
  const profile = refs?.profile;
  const features = refs?.features ?? [];
  const signalEntries = Object.entries(clip.signals ?? {}).filter(([, v]) => typeof v === "string" || typeof v === "number");

  return (
    <div className="stack-lg">
      <Help>
        <strong className="help-lead">Padrões de referência são hipóteses.</strong> Eles vêm de vídeos públicos parecidos e servem como ponto de partida para testar. Nenhum deles
        garante desempenho, e você pode desligar cada um em <Link to="/referencias">Referências e perfis</Link>.
      </Help>

      <section className="stack-sm">
        <h3>Perfil de edição</h3>
        <dl className="kv">
          <dt>Perfil</dt>
          <dd>{clip.profile_name || "—"}</dd>
          {clip.profile_reason && (
            <>
              <dt>Por que este perfil</dt>
              <dd>{clip.profile_reason}</dd>
            </>
          )}
          {profile && (
            <>
              <dt>Base usada</dt>
              <dd>{profile.game ? `Referências de ${profile.game}` : "Perfil genérico (sem referências específicas do jogo)"}</dd>
              <dt>Amostra</dt>
              <dd className="num">{profile.sample > 0 ? plural(profile.sample, "vídeo de referência", "vídeos de referência") : "nenhum vídeo de referência"}</dd>
              <dt>Analisado em</dt>
              <dd className="mono">{profile.analyzed_at ? fmtDateTime(profile.analyzed_at) : "ainda não analisado"}</dd>
            </>
          )}
        </dl>
      </section>

      <section className="stack-sm">
        <h3>O que foi considerado</h3>
        {features.length === 0 ? (
          <p className="muted">Este corte não guarda a lista de padrões (foi criado manualmente ou é uma variação antiga). A edição seguiu a base editorial do perfil.</p>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Característica</th>
                  <th>Valor</th>
                  <th>Fonte</th>
                  <th>Evidência</th>
                  <th className="right">Amostra</th>
                  <th>Confiança</th>
                  <th>Uso</th>
                </tr>
              </thead>
              <tbody>
                {features.map((f, i) => (
                  <tr key={i}>
                    <td className="strong">{f.feature}</td>
                    <td>{f.value}</td>
                    <td>{f.source}</td>
                    <td className="soft">{f.evidence || "—"}</td>
                    <td className="right mono">{f.sample > 0 ? fmtNumber(f.sample) : "—"}</td>
                    <td>{f.confidence}</td>
                    <td>{f.applied ? <Badge tone="outline">Aplicado</Badge> : <Badge>Só informativo</Badge>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="stack-sm">
        <h3>Por que este trecho foi escolhido</h3>
        <p>{clip.reason || "Sem justificativa registrada."}</p>
        {signalEntries.length > 0 && (
          <dl className="kv small">
            {signalEntries.map(([key, value]) => (
              <Fragment key={key}>
                <dt>{key.replace(/_/g, " ")}</dt>
                <dd className={typeof value === "number" ? "mono" : undefined}>{typeof value === "number" ? fmtNumber(value, 2) : String(value)}</dd>
              </Fragment>
            ))}
          </dl>
        )}
        {clip.score > 0 && <p className="small muted">Nota de seleção {fmtNumber(clip.score)} de 100. É uma métrica do Clipador para ordenar candidatos, não uma previsão de resultado.</p>}
      </section>
    </div>
  );
}
