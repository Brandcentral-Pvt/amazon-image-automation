import { useState, type FormEvent } from "react";
import { ArrowRight, KeyRound, Layers3 } from "lucide-react";
import { ApiClient, DEFAULT_API_URL, normalizeApiUrl } from "../lib/api";
import { useSession } from "../context";
import { ErrorNotice } from "./Common";
import type { LoginResult } from "../types";

export function ConnectionScreen() {
  const { connect, connection } = useSession();
  const [url, setUrl] = useState(connection?.url || DEFAULT_API_URL);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      if (window.location.protocol !== "https:" &&
          !["127.0.0.1", "localhost", "[::1]"].includes(window.location.hostname))
        throw new Error("Open the dashboard over HTTPS before signing in remotely.");
      const endpoint = normalizeApiUrl(url);
      const parsed = new URL(endpoint);
      if (parsed.protocol !== "https:" && !["127.0.0.1", "localhost", "[::1]"].includes(parsed.hostname))
        throw new Error("Use an HTTPS server address when signing in from another computer.");
      const result = await new ApiClient({ url: endpoint, token: "" }).post<LoginResult>(
        "/api/auth/login", { username: username.trim(), password },
      );
      if (!result?.token || !result.user?.id) throw new Error("The server did not return a valid user session.");
      setPassword("");
      connect({ url: endpoint, token: result.token });
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="connection-page">
      <div className="connection-intro">
        <span className="brand-icon"><Layers3 size={27} /></span>
        <h1>Amazon image workspace</h1>
        <p>Manage product references, generation jobs and image review from one workspace.</p>
      </div>
      <section className="connection-card">
        <KeyRound size={24} className="accent" />
        <h2>Sign in to your workspace</h2>
        <p className="muted">Use the individual account created by your administrator.</p>
        <form onSubmit={submit}>
          <label>Username
            <input value={username} onChange={(e) => setUsername(e.target.value)}
              autoComplete="username" maxLength={64} required />
          </label>
          <label>Password
            <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password" maxLength={128} required />
          </label>
          <details className="help-details">
            <summary>Server connection</summary>
            <label>API server address
              <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} required />
            </label>
          </details>
          <ErrorNotice error={error} />
          <button className="button primary full" type="submit" disabled={busy}>
            {busy ? "Signing in..." : "Sign in"} <ArrowRight size={17} />
          </button>
        </form>
      </section>
    </main>
  );
}
