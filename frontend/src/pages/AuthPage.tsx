import { useState, type FormEvent } from "react";
import { api, errorMessage, type User } from "../api";
import { Button, Field, Notice, TextInput } from "../components/ui";

/** Primeiro acesso (cria o administrador) ou login. */
export function AuthPage({ setup, onDone }: { setup: boolean; onDone: (user: User) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const name = username.trim();
    if (name.length < 3) return setError("O usuário precisa ter pelo menos 3 caracteres.");
    if (password.length < 8) return setError("A senha precisa ter pelo menos 8 caracteres.");
    if (setup && password !== confirm) return setError("As duas senhas não são iguais.");
    setBusy(true);
    setError(null);
    try {
      const res = setup ? await api.setup(name, password) : await api.login(name, password);
      onDone(res.user);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <div className="auth">
      <form className="auth-box" onSubmit={submit} noValidate>
        <div className="brand">
          <span className="brand-mark" aria-hidden="true" />
          Clipador
        </div>
        <div className="stack-sm">
          <h1>{setup ? "Criar administrador" : "Entrar"}</h1>
          <p className="auth-note">
            {setup
              ? "Este é o primeiro acesso. Crie o usuário que vai administrar o Clipador neste computador."
              : "Use o usuário e a senha criados no primeiro acesso."}
          </p>
        </div>
        {error && <Notice tone="danger">{error}</Notice>}
        <Field label="Usuário">
          <TextInput value={username} onChange={setUsername} autoComplete="username" autoFocus required />
        </Field>
        <Field label="Senha" hint={setup ? "Mínimo de 8 caracteres." : undefined}>
          <TextInput value={password} onChange={setPassword} type="password" autoComplete={setup ? "new-password" : "current-password"} required />
        </Field>
        {setup && (
          <Field label="Repita a senha">
            <TextInput value={confirm} onChange={setConfirm} type="password" autoComplete="new-password" required />
          </Field>
        )}
        <Button type="submit" variant="primary" busy={busy}>
          {setup ? "Criar e entrar" : "Entrar"}
        </Button>
      </form>
    </div>
  );
}
