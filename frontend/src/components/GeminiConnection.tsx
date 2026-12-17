import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, Chrome, RefreshCw, ShieldCheck } from "lucide-react";
import { useApi, useResource } from "../context";
import type { GeminiConnection } from "../types";
import { Badge, ErrorNotice, Loading, Notice, Panel } from "./Common";

type Action = "connect" | "start" | "verify";
const endpoint = "/api/gemini/connection";

export function GeminiConnectionPanel({
  compact = false,
  provider = "gemini",
}: {
  compact?: boolean;
  provider?: "gemini" | "chatgpt";
}) {
  const api = useApi();
  const result = useResource<GeminiConnection>(endpoint, 12000);
  const attemptedAutoCheck = useRef(false);
  const [working, setWorking] = useState<Action | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [message, setMessage] = useState("");

  async function act(action: Action) {
    setWorking(action);
    setError(null);
    setMessage("");
    try {
      let next = await api.post<GeminiConnection>("/api/gemini/" + action, {});
      // Chrome reachability alone is not successful Google authentication.
      if (action === "start" && next.browserConnected) {
        next = await api.post<GeminiConnection>("/api/gemini/verify", {});
      }
      setMessage(
        action === "connect"
          ? `Chrome opened for ${account} sign-in. Complete login there, then close that Chrome window before starting the saved session.`
          : action === "start" && next.state === "ready"
            ? `Your saved Chrome profile was reused. ${label} is ready.`
            : action === "start"
              ? `Chrome was started with your saved profile. Check the ${label} tab if a sign-in is requested.`
              : next.state === "ready"
                ? `${label}'s prompt editor is available.`
                : "The browser was checked. Follow the connection instructions below.",
      );
    } catch (cause) {
      setError(cause);
    } finally {
      setWorking(null);
      await result.refetch().catch(() => undefined);
    }
  }

  const status = result.data;
  // The API names the provider it checked; the page's setting covers older servers.
  const chatgpt = (status?.provider || provider) === "chatgpt";
  const label = status?.providerLabel || (chatgpt ? "ChatGPT" : "Gemini");
  const account = chatgpt ? "ChatGPT" : "Google";
  const supported = status?.browserMode === "existing";
  const ready = status?.state === "ready";
  const connected = Boolean(status?.browserConnected);
  useEffect(() => {
    if (!status || status.state !== "browser_ready" || !connected || attemptedAutoCheck.current)
      return;
    attemptedAutoCheck.current = true;
    void act("verify");
    // Check only once automatically; polling must not interfere with jobs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connected, status?.state]);

  if (status?.browserMode === "dedicated") return (
    <Panel title="Dedicated generation browsers">
      <p>Manage separate provider profiles from User management.</p>
      <Link className="button secondary" to="/users">Open User management</Link>
    </Panel>
  );
  return (
    <Panel className={compact ? "gemini-connection compact" : "gemini-connection"} title={`${label} connection`}>
      {result.isPending ? (
        <Loading label="Checking Chrome connection" />
      ) : (
        <>
          <div className="gemini-connection-summary">
            <div className="row wrap">
              <Chrome size={19} aria-hidden="true" />
              <strong>{ready ? `${label} ready` : connected ? "Chrome is open" : status?.profileSaved ? "Saved Chrome profile" : `${label} not connected`}</strong>
              <Badge status={ready ? "available" : connected ? "reachable" : "unavailable"} />
            </div>
            <p className="muted small-text">{status?.detail || `Open the connection controls to check ${label}.`}</p>
          </div>
          {ready && (
            <div className="gemini-verified-note">
              <CheckCircle2 size={17} aria-hidden="true" />
              <span>{label}'s editor was checked in your saved Chrome profile. {account} can still expire a session later.</span>
            </div>
          )}
          {!compact && status?.profilePath && (
            <p className="muted small-text">Saved profile on the API computer: <code>{status.profilePath}</code></p>
          )}
          <div className="row wrap gemini-connect-actions">
            {supported && !connected && (
              <>
                <button
                  type="button"
                  className="button primary"
                  disabled={Boolean(working)}
                  onClick={() => void act(status?.profileSaved ? "start" : "connect")}
                >
                  <Chrome size={16} />
                  {status?.profileSaved ? `Start saved ${label} session` : `Connect ${label}`}
                </button>
                {status?.profileSaved && (
                  <button
                    type="button"
                    className="button secondary"
                    disabled={Boolean(working)}
                    onClick={() => void act("connect")}
                  >
                    Sign in again
                  </button>
                )}
              </>
            )}
            {supported && connected && (
              <button
                type="button"
                className="button secondary"
                disabled={Boolean(working)}
                onClick={() => void act("verify")}
              >
                <RefreshCw size={16} className={working === "verify" ? "spin" : undefined} />
                {ready ? "Check again" : `Check ${label} login`}
              </button>
            )}
            {!supported && <Link className="button secondary" to="/settings">Switch to Existing Chrome</Link>}
          </div>
          {working && (
            <p className="small-text muted" role="status">
              {working === "connect" ? `Opening normal Chrome for ${account} sign-in...` : working === "start" ? `Starting Chrome and checking ${label}...` : `Checking the ${label} editor...`}
            </p>
          )}
          {status?.state === "sign_in_open" && (
            <p className="small-text">
              <strong>Next:</strong> Sign in to {account} in the Chrome window, close all windows using that dedicated profile, then choose <strong>Start saved {label} session</strong>. Chrome saves the session in its own profile.
            </p>
          )}
          {status?.state === "needs_login" && (
            <p className="small-text">
              {chatgpt ? "ChatGPT is signed out" : "Google requires you to sign in again"}. Close the automation Chrome window, select <strong>Sign in again</strong>, sign in normally, close that window and start the saved session.
            </p>
          )}
          {status?.profileSaved && !ready && !connected && status.state !== "sign_in_open" && (
            <p className="small-text muted">
              Start reuses the same profile. If Chrome says the profile is already open, close the normal sign-in window first.
            </p>
          )}
          <ErrorNotice error={result.error} onRetry={() => void result.refetch()} />
          <ErrorNotice error={error} />
          {message && !error && <Notice success={ready}>{message}</Notice>}
          {!compact && (
            <p className="small-text muted gemini-profile-note">
              <ShieldCheck size={15} aria-hidden="true" />
              {account} cookies remain inside Chrome's persistent profile. They are never exported to the dashboard or stored in the API. Chrome must run on the same computer as the API. {account} may require another login.
            </p>
          )}
        </>
      )}
    </Panel>
  );
}
