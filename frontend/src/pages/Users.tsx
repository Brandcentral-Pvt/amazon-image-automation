import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Heading, Panel, Loading, ErrorNotice, Notice } from "../components/Common";
import { useApi, useResource, useSession } from "../context";
import type { AuthAudit, User, UserRole } from "../types";

const blank = { username: "", name: "", password: "", role: "employee" as UserRole };

interface WorkerProfile {
  userId: string; username: string; name: string; active: boolean;
  assigned: boolean; state: string; detail: string; port?: number; profileSaved?: boolean;
}
interface WorkerOverview {
  mode: "shared" | "dedicated"; maxWorkers: number; tabBudget: number; profiles: WorkerProfile[];
}
function WorkerProfilesPanel() {
  const api = useApi();
  const workers = useResource<WorkerOverview>("/api/workers", 15000);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [message, setMessage] = useState("");
  async function act(userId: string, action: "connect" | "start" | "verify") {
    setBusy(true); setError(null); setMessage("");
    try {
      await api.post(`/api/workers/${userId}/${action}`, {});
      setMessage(action === "connect"
        ? "Sign in using the Chrome window on the server. Close all windows using that profile before starting it."
        : "Browser action completed. Check the status below.");
    } catch (e) { setError(e); }
    finally { setBusy(false); void workers.refetch(); }
  }
  return <Panel title="Generation browsers">
    <ErrorNotice error={workers.error || error} />
    {message && <Notice success>{message}</Notice>}
    {workers.data?.mode === "shared" && <Notice>Shared mode runs one job at a time. To enable parallel user jobs, configure dedicated worker profiles in config.yaml on the server and restart the API.</Notice>}
    {workers.data?.mode === "dedicated" && <Notice>Up to {workers.data.maxWorkers} concurrent jobs; {workers.data.tabBudget} total generation tabs configured. Sign in separately in each Chrome profile using an authorized provider account. Browser controls run on the API computer and require an idle queue.</Notice>}
    {workers.data?.profiles?.map(profile => <div key={profile.userId} className="row wrap" style={{ padding: "12px 0", borderBottom: "1px solid var(--border)" }}>
      <div style={{ flex: 1, minWidth: 240 }}>
        <strong>{profile.name} ({profile.username})</strong>
        <p className="muted small-text">User ID: <code>{profile.userId}</code></p>
        {workers.data?.mode === "dedicated" && <><p className="small-text">{profile.assigned ? `Port ${profile.port ?? "?"}: ${profile.state.replaceAll("_", " ")}` : "Not assigned"}</p><p className="muted small-text">{profile.detail}</p></>}
      </div>
      {workers.data?.mode === "dedicated" && profile.active && profile.assigned && <div className="row wrap">
        <button className="button secondary" disabled={busy} onClick={() => void act(profile.userId, "connect")}>Connect</button>
        <button className="button secondary" disabled={busy || !profile.profileSaved} onClick={() => void act(profile.userId, "start")}>Start saved session</button>
        <button className="button secondary" disabled={busy || !profile.profileSaved} onClick={() => void act(profile.userId, "verify")}>Check editor</button>
      </div>}
    </div>)}
  </Panel>;
}

export function UsersPage({ current }: { current: User }) {
  const api = useApi();
  const queries = useQueryClient();
  const users = useResource<User[]>("/api/users");
  const audits = useResource<AuthAudit[]>("/api/users/audit");
  const [create, setCreate] = useState(blank);
  const [selected, setSelected] = useState<User | null>(null);
  const [temporary, setTemporary] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [message, setMessage] = useState("");

  async function mutate(action: () => Promise<unknown>, success: string) {
    if (busy) return;
    setBusy(true); setError(null); setMessage("");
    try {
      await action();
      setMessage(success);
      await queries.invalidateQueries({ queryKey: [api.key] });
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }
  function add(event: FormEvent) {
    event.preventDefault();
    void mutate(async () => {
      await api.post("/api/users", create);
      setCreate(blank);
    }, "Account created. The employee must change their temporary password.");
  }
  function update(event: FormEvent) {
    event.preventDefault();
    const target = selected;
    if (!target) return;
    void mutate(async () => {
      await api.post("/api/users/" + target.id + "/update", {
        name: target.name, role: target.role, active: target.active,
      });
      setSelected(null);
    }, "Account updated.");
  }
  function reset(event: FormEvent) {
    event.preventDefault();
    const target = selected;
    if (!target || target.id === current.id) return;
    void mutate(async () => {
      await api.post("/api/users/" + target.id + "/reset-password", { password: temporary });
      setTemporary("");
    }, "Temporary password set. Existing sessions have been revoked.");
  }
  return <>
    <Heading title="User management" description="Create employee accounts, manage roles and revoke access." />
    <ErrorNotice error={error} />
    {message && <Notice success>{message}</Notice>}
    <WorkerProfilesPanel />
    <Panel title="Create account">
      <form className="form-grid" onSubmit={add}>
        <label>Username<input value={create.username} onChange={e => setCreate({...create, username:e.target.value})} required pattern="[A-Za-z0-9][A-Za-z0-9._-]{2,63}" autoComplete="off" /></label>
        <label>Full name<input value={create.name} onChange={e => setCreate({...create, name:e.target.value})} required maxLength={100}/></label>
        <label>Role<select value={create.role} onChange={e => setCreate({...create, role:e.target.value as UserRole})}><option value="employee">Employee</option><option value="admin">Administrator</option></select></label>
        <label>Temporary password<input type="password" value={create.password} onChange={e => setCreate({...create, password:e.target.value})} minLength={15} maxLength={128} autoComplete="new-password" required /></label>
        <div><button className="button primary" disabled={busy} type="submit">Create user</button></div>
      </form>
    </Panel>
    <Panel title="Accounts">
      <ErrorNotice error={users.error} onRetry={() => void users.refetch()} />
      {users.isLoading ? <Loading /> : <div className="table-scroll">
        <table><thead><tr><th>Name</th><th>Username</th><th>Role</th><th>Status</th><th>Action</th></tr></thead>
          <tbody>{users.data?.map(u => <tr key={u.id}><td>{u.name}{u.id === current.id ? " (you)" : ""}</td><td>{u.username}</td><td>{u.role === "admin" ? "Administrator" : "Employee"}</td><td>{!u.active ? "Disabled" : u.mustChangePassword ? "Password change required" : "Active"}</td>
            <td><button className="button small secondary" onClick={() => {setSelected({...u}); setTemporary(""); setError(null);}}>Manage</button></td></tr>)}</tbody>
        </table>
      </div>}
    </Panel>
    {selected && <Panel title={"Manage " + selected.username} action={<button className="button text" onClick={() => {setSelected(null);setTemporary("");}}>Close</button>}>
      <form className="form-grid" onSubmit={update}>
        <label>Display name<input value={selected.name} onChange={e=>setSelected({...selected,name:e.target.value})} required maxLength={100}/></label>
        <label>Account role<select disabled={selected.id===current.id} value={selected.role} onChange={e=>setSelected({...selected,role:e.target.value as UserRole})}><option value="employee">Employee</option><option value="admin">Administrator</option></select></label>
        <label className="check-field"><input type="checkbox" disabled={selected.id===current.id} checked={selected.active} onChange={e=>setSelected({...selected,active:e.target.checked})}/> Active account</label>
        <div><button className="button primary" disabled={busy} type="submit">Save changes</button></div>
      </form>
      {selected.id!==current.id && <form className="form-grid" onSubmit={reset}>
        <label>New temporary password<input value={temporary} onChange={e=>setTemporary(e.target.value)} type="password" minLength={15} maxLength={128} autoComplete="new-password" required /></label>
        <div><button className="button secondary" type="submit" disabled={busy}>Reset password</button></div>
      </form>}
    </Panel>}
    <Panel title="Account activity">
      <ErrorNotice error={audits.error} onRetry={() => void audits.refetch()} />
      {audits.isLoading ? <Loading /> : <div className="table-scroll"><table><thead><tr><th>Time</th><th>Action</th><th>Actor</th><th>Account</th></tr></thead><tbody>
        {audits.data?.map(a => <tr key={a.id}><td>{new Date(a.at*1000).toLocaleString()}</td><td>{a.action.replaceAll("_"," ")}</td><td>{users.data?.find(u=>u.id===a.actor_id)?.username || (a.actor_id ? "Unknown" : "Local server")}</td><td>{users.data?.find(u=>u.id===a.target_id)?.username || "Unknown"}</td></tr>)}
      </tbody></table></div>}
    </Panel>
  </>;
}

export function AccountPage({ user }: { user: User }) {
  const api = useApi();
  const { connect } = useSession();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  async function change(event: FormEvent) {
    event.preventDefault(); setError(null);
    if (next !== confirm) {setError(new Error("Passwords do not match."));return;}
    setBusy(true);
    try {
      await api.post("/api/auth/password", { currentPassword: current, password: next });
      connect(null);
    } catch(e) {setError(e);} finally {setBusy(false);}
  }
  return <>
    <Heading title={user.mustChangePassword ? "Change your temporary password" : "My account"}
      description={user.mustChangePassword ? "Choose a new password before using the workspace." : user.name + " (" + user.username + ")"} />
    {!user.mustChangePassword && user.role === "employee" && <Notice>Your account can access only sellers assigned by your administrator.</Notice>}
    <Panel title="Change password">
      <form className="form-grid" onSubmit={change}>
        <label>Current password<input type="password" value={current} onChange={e=>setCurrent(e.target.value)} autoComplete="current-password" maxLength={128} required/></label>
        <label>New password<input type="password" value={next} onChange={e=>setNext(e.target.value)} autoComplete="new-password" minLength={15} maxLength={128} required/></label>
        <label>Confirm new password<input type="password" value={confirm} onChange={e=>setConfirm(e.target.value)} autoComplete="new-password" minLength={15} maxLength={128} required/></label>
        <ErrorNotice error={error}/>
        <div><button className="button primary" type="submit" disabled={busy}>{busy?"Saving...":"Change password and sign in again"}</button></div>
      </form>
    </Panel>
  </>;
}
