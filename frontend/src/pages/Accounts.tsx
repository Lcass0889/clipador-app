// Contas: uma ficha por plataforma (estado e o botão de conectar) e a lista das contas conectadas.
// Conectar abre um assistente (criar o app › chaves › autorizar); o calendário de cada conta abre num diálogo.
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, type Account, type AccountsResponse, type PlatformInfo } from "../api";
import { useConfirm, useToast } from "../components/Feedback";
import { Icon } from "../components/Icon";
import { Badge, Button, Empty, LoadError, Notice, PageHeader, PlatformDot, Skeleton, Switch } from "../components/ui";
import { fmtNumber, tzLabel } from "../format";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";
import { AccountSettingsDialog, scheduleSummary } from "./accounts/AccountSettings";
import { ConnectWizard, type WizardStep } from "./accounts/ConnectWizard";

const PLATFORM_USE: Record<string, string> = {
  youtube: "Shorts e cortes longos horizontais",
  instagram: "Contas profissionais",
  tiktok: "Caixa de entrada ou Direct Post",
};

const accountName = (a: Account) => a.label || a.username || `Conta ${a.id}`;

// ---------------------------------------------------------------------------- ficha da plataforma
function PlatformCard({
  platform,
  accounts,
  onConnect,
  onReconnect,
  onKeys,
}: {
  platform: PlatformInfo;
  accounts: Account[];
  onConnect: () => void;
  onReconnect: (account: Account) => void;
  onKeys: () => void;
}) {
  const ok = accounts.filter((a) => a.status === "connected");
  const broken = accounts.filter((a) => a.status !== "connected");
  let state: { tone: "ok" | "warn" | "danger" | "neutral" | "outline"; label: string; text: string };
  if (!platform.configured) state = { tone: "outline", label: "Não configurado", text: "Primeiro você cria um app seu na plataforma. É uma vez só e o assistente mostra cada passo." };
  else if (broken.length > 0) state = { tone: "danger", label: "Precisa reconectar", text: `${broken.map(accountName).join(", ")} perdeu o acesso. Reconecte para voltar a publicar.` };
  else if (ok.length > 0) state = { tone: "ok", label: ok.length === 1 ? "1 conta" : `${fmtNumber(ok.length)} contas`, text: ok.map(accountName).join(", ") };
  else state = { tone: "neutral", label: "App pronto", text: "Falta autorizar a conta onde os cortes vão ser publicados." };

  return (
    <article className="acc-card" data-platform={platform.key} aria-label={platform.name}>
      <header className="acc-card-head">
        <span className="acc-card-logo" aria-hidden="true">
          <PlatformDot platform={platform.key} />
        </span>
        <div className="acc-card-title">
          <h2>{platform.name}</h2>
          <span>{PLATFORM_USE[platform.key] ?? ""}</span>
        </div>
        <Badge tone={state.tone}>{state.label}</Badge>
      </header>
      <p className="acc-card-text">{state.text}</p>
      <div className="acc-card-actions">
        {platform.configured && broken.length > 0 ? (
          <Button variant="primary" icon="refresh" onClick={() => onReconnect(broken[0])}>
            {broken.length === 1 ? "Reconectar" : `Reconectar ${accountName(broken[0])}`}
          </Button>
        ) : (
          <Button variant={ok.length > 0 ? "default" : "primary"} icon={platform.configured ? "plus" : "link"} onClick={onConnect}>
            {!platform.configured ? "Configurar e conectar" : ok.length > 0 ? "Conectar outra conta" : "Conectar conta"}
          </Button>
        )}
        {platform.configured && (
          <Button variant="ghost" size="sm" onClick={onKeys}>
            Chaves do app
          </Button>
        )}
      </div>
    </article>
  );
}

// ---------------------------------------------------------------------------- conta conectada
interface RowProps {
  account: Account;
  platform: PlatformInfo | undefined;
  onSettings: () => void;
  onReconnect: () => void;
  onSaved: (account: Account) => void;
  onRemoved: () => void;
}

function AccountRow({ account, platform, onSettings, onReconnect, onSaved, onRemoved }: RowProps) {
  const busy = useBusy();
  const confirm = useConfirm();
  const name = accountName(account);
  const connected = account.status === "connected";
  const platformName = platform?.name ?? account.platform_name;

  const toggle = async (patch: { auto_publish?: boolean; paused?: boolean }, key: string, success: string) => {
    const updated = await busy.run(key, () => api.patchAccount(account.id, patch), success);
    if (updated) onSaved(updated);
  };
  const disconnect = async () => {
    const ok = await confirm({
      title: "Desconectar conta",
      message: (
        <>
          “{name}” ({platformName}) será desconectada: o acesso é revogado na plataforma quando possível, os tokens guardados são apagados e as publicações agendadas
          ou aguardando aprovação desta conta são canceladas. Os posts já publicados continuam na plataforma.
        </>
      ),
      confirmLabel: "Desconectar",
      danger: true,
    });
    if (!ok) return;
    const res = await busy.run("remove", () => api.deleteAccount(account.id), "Conta desconectada.");
    if (res) onRemoved();
  };

  return (
    <li className={`acc-row ${connected ? "" : "is-broken"}`} data-platform={account.platform}>
      <span className="acc-avatar" aria-hidden="true">
        {name.replace(/^@/, "").trim().charAt(0).toUpperCase() || "?"}
        <PlatformDot platform={account.platform} />
      </span>
      <div className="acc-row-id">
        <div className="acc-row-name">
          <h3 className="break">{name}</h3>
          {!connected ? <Badge tone="danger">Precisa reconectar</Badge> : account.paused ? <Badge tone="warn">Pausada</Badge> : null}
        </div>
        <p className="acc-row-meta">
          <span>{platformName}</span>
          {account.username && account.username !== account.label && <span className="break">{account.username}</span>}
        </p>
        <p className="acc-row-schedule" title={`Fuso ${tzLabel(account.timezone)}`}>
          <Icon name="clock" size={13} />
          {scheduleSummary(account)}
        </p>
        {!connected && <p className="acc-row-problem">{account.status_detail || "O acesso a esta conta não vale mais."}</p>}
      </div>
      <div className="acc-row-auto">
        <Switch
          label="Publicar automaticamente"
          checked={account.auto_publish}
          disabled={busy.is("auto") || !connected}
          onChange={(v) => toggle({ auto_publish: v }, "auto", v ? "Publicação automática ligada nesta conta." : "Publicação automática desligada nesta conta.")}
        />
      </div>
      <div className="acc-row-actions">
        {!connected ? (
          <Button size="sm" variant="primary" icon="refresh" onClick={onReconnect}>
            Reconectar
          </Button>
        ) : (
          <Button size="sm" icon="calendar" onClick={onSettings}>
            Calendário e opções
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          icon={account.paused ? "play" : "pause"}
          busy={busy.is("paused")}
          onClick={() => toggle({ paused: !account.paused }, "paused", account.paused ? "Conta reativada." : "Conta pausada: nada é enviado por ela.")}
        >
          {account.paused ? "Retomar" : "Pausar"}
        </Button>
        <Button size="sm" variant="ghost" className="is-danger" busy={busy.is("remove")} onClick={disconnect}>
          Desconectar
        </Button>
      </div>
    </li>
  );
}

// ---------------------------------------------------------------------------- página
type Wizard = { platform: PlatformInfo; reconnect?: Account; step?: WizardStep };

export function AccountsPage() {
  const toast = useToast();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const handledReturn = useRef(false);
  const { data, error, loading, reload, setData } = usePolling(() => api.accounts(), []);
  const projects = usePolling(() => api.projects(), []);
  const [wizard, setWizard] = useState<Wizard | null>(null);
  const [settings, setSettings] = useState<{ id: number; justConnected?: boolean } | null>(null);

  // Retorno do OAuth no modo web: o backend redireciona para /contas?conectado=… ou ?erro=…
  useEffect(() => {
    const ok = params.get("conectado");
    const err = params.get("erro");
    if ((!ok && !err) || handledReturn.current) return;
    handledReturn.current = true;
    if (ok) toast.ok(ok);
    if (err) toast.error(err);
    navigate("/contas", { replace: true });
  }, [params, toast, navigate]);

  const fetchNow = useCallback(async (): Promise<AccountsResponse | null> => {
    try {
      const fresh = await api.accounts();
      setData(fresh);
      return fresh;
    } catch {
      return null;
    }
  }, [setData]);

  const replaceAccount = (account: Account) => setData((d) => (d ? { ...d, accounts: d.accounts.map((a) => (a.id === account.id ? account : a)) } : d));
  const platformOf = (key: string) => data?.platforms.find((p) => p.key === key);
  // a ficha do assistente acompanha os dados novos (ex.: "configured" depois de salvar as chaves)
  const wizardPlatform = wizard ? (platformOf(wizard.platform.key) ?? wizard.platform) : null;
  const settingsAccount = settings ? data?.accounts.find((a) => a.id === settings.id) : undefined;
  const settingsPlatform = settingsAccount ? platformOf(settingsAccount.platform) : undefined;
  const broken = data?.accounts.filter((a) => a.status !== "connected") ?? [];

  return (
    <div className="stack-lg">
      <PageHeader
        title="Contas"
        description="Conecte os canais onde o Clipador publica e defina quando cada um posta."
        help="O Clipador publica pelas APIs oficiais, usando um app seu em cada plataforma. Na primeira vez, o assistente mostra como criar o app e onde colar as chaves; depois, conectar outra conta é só autorizar no navegador. A autorização é a única etapa que abre fora do programa."
      />
      {loading && !data ? (
        <Skeleton variant="stats" />
      ) : error && !data ? (
        <LoadError message={error} onRetry={reload} />
      ) : data ? (
        <>
          {error && (
            <Notice tone="warn" title="Não foi possível atualizar agora">
              {error}
            </Notice>
          )}
          {broken.length > 0 && (
            <Notice tone="danger" title={broken.length === 1 ? "Uma conta precisa reconectar" : `${fmtNumber(broken.length)} contas precisam reconectar`}>
              Enquanto isso, nada é publicado por {broken.length === 1 ? "ela" : "elas"}. Use “Reconectar” na lista abaixo.
            </Notice>
          )}

          <section className="acc-cards" aria-label="Plataformas">
            {data.platforms.map((p) => (
              <PlatformCard
                key={p.key}
                platform={p}
                accounts={data.accounts.filter((a) => a.platform === p.key)}
                onConnect={() => setWizard({ platform: p })}
                onReconnect={(account) => setWizard({ platform: p, reconnect: account })}
                onKeys={() => setWizard({ platform: p, step: "keys" })}
              />
            ))}
          </section>

          <section className="panel acc-connected" aria-labelledby="acc-connected-title">
            <header className="panel-head">
              <h2 id="acc-connected-title">
                Contas conectadas {data.accounts.length > 0 && <span className="acc-count">{fmtNumber(data.accounts.length)}</span>}
              </h2>
            </header>
            {data.accounts.length === 0 ? (
              <Empty icon="user" title="Nenhuma conta conectada ainda">
                Escolha uma plataforma acima para conectar. Sem conta, os cortes aprovados podem ser exportados para postar manualmente.
              </Empty>
            ) : (
              <ul className="acc-rows">
                {data.accounts.map((account) => (
                  <AccountRow
                    key={account.id}
                    account={account}
                    platform={platformOf(account.platform)}
                    onSettings={() => setSettings({ id: account.id })}
                    onReconnect={() => {
                      const p = platformOf(account.platform);
                      if (p) setWizard({ platform: p, reconnect: account });
                    }}
                    onSaved={replaceAccount}
                    onRemoved={() => void reload()}
                  />
                ))}
              </ul>
            )}
          </section>
        </>
      ) : null}

      {wizard && wizardPlatform && data && (
        <ConnectWizard
          platform={wizardPlatform}
          accounts={data.accounts}
          writable={data.app_writable !== false}
          reconnect={wizard.reconnect}
          initialStep={wizard.step}
          onAccounts={setData}
          reload={fetchNow}
          onClose={() => setWizard(null)}
          onConfigure={(account) => {
            setWizard(null);
            setSettings({ id: account.id, justConnected: true });
          }}
        />
      )}
      {settings && settingsAccount && settingsPlatform && data && (
        <AccountSettingsDialog
          account={settingsAccount}
          platform={settingsPlatform}
          projects={projects.data ?? []}
          timezones={data.timezones}
          justConnected={settings.justConnected}
          onClose={() => setSettings(null)}
          onSaved={replaceAccount}
        />
      )}
    </div>
  );
}
