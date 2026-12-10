import { useState, type FormEvent } from "react";
import { ArrowRight, KeyRound, Layers3 } from "lucide-react";
import { ApiClient, DEFAULT_API_URL, normalizeApiUrl } from "../lib/api";
import { useSession } from "../context";
import { ErrorNotice } from "./Common";
import type { Health } from "../types";

export function ConnectionScreen() {
  const { connect, connection } = useSession();
  const [url, setUrl] = useState(connection?.url || DEFAULT_API_URL);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      if (!token.trim())
        throw new Error("Enter the API token from your local server.");
      const value = { url: normalizeApiUrl(url), token: token.trim() };
      await new ApiClient(value).get<Health>("/api/health");
      connect(value);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="connection-page">
      <div className="connection-intro">
        <span className="brand-icon">
          <Layers3 size={27} />
        </span>
        <p className="eyebrow">AMAZON IMAGE AUTOMATION</p>
        <h1>
          Your product image
          <br />
          workspace.
        </h1>
        <p>
          Collect product references, create eight images with Gemini, and
          review every output in one place.
        </p>
        <div className="connection-steps">
          <span>
            01 <b>Collect references</b>
          </span>
          <span>
            02 <b>Generate with Gemini</b>
          </span>
          <span>
            03 <b>Review and download</b>
          </span>
        </div>
      </div>
      <section className="connection-card">
        <KeyRound size={24} className="accent" />
        <h2>Connect to your server</h2>
        <p className="muted">
          Start the API on the computer running the pipeline, then use its access
          token. The token stays in this browser tab's session storage.
        </p>
        <form onSubmit={submit}>
          <label>
            API server address
            <input
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              autoComplete="url"
              required
            />
          </label>
          <label>
            API token
            <input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              autoComplete="off"
              spellCheck={false}
              required
              placeholder="Paste your local API token"
            />
          </label>
          <ErrorNotice error={error} />
          <button className="button primary full" type="submit" disabled={busy}>
            {busy ? "Checking connection..." : "Connect workspace"}
            <ArrowRight size={17} />
          </button>
        </form>
        <details className="help-details">
          <summary>Where do I get the token?</summary>
          <p>
            The server reads <code>API_TOKEN</code> or creates{" "}
            <code>.api-token</code> in the repository. Copy that value locally.
            Do not include it in screenshots or shared links.
          </p>
          <p>
            API: <code>python -m src.api_server</code>
            <br />
            Dashboard: <code>cd frontend</code>, then <code>npm run dev</code>.
          </p>
        </details>
      </section>
    </main>
  );
}
