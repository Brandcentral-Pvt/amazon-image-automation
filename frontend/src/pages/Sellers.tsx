import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useApi, useResource } from "../context";
import { ErrorNotice, Heading, Loading, Notice, Panel } from "../components/Common";
import type { OutputFolders, Seller, SellerAudit, User } from "../types";

const initial = { name: "", folder: "", employeeIds: [] as string[], adoptExisting: false };
const slug = (name: string) => "seller-" + name.toLowerCase().trim().replace(/[^a-z0-9]+/g, "-").replace(/-+$/, "").slice(0, 55);

function EmployeePicker({ employees, value, onChange }: { employees: User[]; value: string[]; onChange: (value: string[]) => void }) {
  return <fieldset>
    <legend>Assigned employees</legend>
    {employees.length ? <div className="slot-options">
      {employees.map(employee => <label className="check-option" key={employee.id}>
        <input type="checkbox" checked={value.includes(employee.id)}
          onChange={e => onChange(e.target.checked ? [...value, employee.id] : value.filter(id => id !== employee.id))} />
        <span>{employee.name} <small className="muted">({employee.username})</small></span>
      </label>)}
    </div> : <p className="muted">Create an active employee account in User management before assigning access.</p>}
  </fieldset>;
}

export function SellersPage() {
  const api = useApi(), queries = useQueryClient();
  const sellers = useResource<Seller[]>("/api/sellers");
  const users = useResource<User[]>("/api/users");
  const folders = useResource<OutputFolders>("/api/outputs");
  const audit = useResource<SellerAudit[]>("/api/sellers/audit");
  const employees = (users.data || []).filter(u => u.active && u.role === "employee");
  const legacy = (folders.data?.details || []).filter(f => !f.sellerId);
  const [create, setCreate] = useState(initial), [editedFolder, setEditedFolder] = useState(false);
  const [selected, setSelected] = useState<Seller | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState<unknown>(), [message, setMessage] = useState("");
  async function save(event: FormEvent, editing: boolean) {
    event.preventDefault();
    setError(null); setMessage("");
    if (editing && !selected) return;
    setBusy(true);
    try {
      if (editing && selected) {
        await api.post("/api/sellers/" + selected.id + "/update", {
          name: selected.name, active: selected.active, employeeIds: selected.employeeIds || [],
        });
        setSelected(null);
        setMessage("Seller updated. Assignment changes are enforced by the server.");
      } else {
        await api.post("/api/sellers", create);
        setCreate(initial); setEditedFolder(false);
        setMessage("Seller created and employees assigned.");
      }
      await queries.invalidateQueries({queryKey: [api.key]});
    } catch (e) { setError(e); }
    finally { setBusy(false); }
  }
  return <>
    <Heading title="Seller management" description="Register seller folders and control which employees can access their products and jobs." />
    <ErrorNotice error={error || users.error || folders.error} />
    {message && <Notice success>{message}</Notice>}
    <Panel title="Create seller">
      <form onSubmit={e => void save(e, false)}>
        <div className="form-grid">
          <label>Seller name<input required maxLength={100} value={create.name}
            onChange={e => setCreate({...create, name: e.target.value, folder: !editedFolder && !create.adoptExisting ? slug(e.target.value) : create.folder})} /></label>
          <label className="check-field"><input type="checkbox" checked={create.adoptExisting}
            onChange={e => {setCreate({...create, adoptExisting: e.target.checked, folder: e.target.checked ? "" : slug(create.name)});setEditedFolder(false);}} /> Register an existing output folder</label>
          {create.adoptExisting ? <label>Existing folder<select aria-label="Existing folder" required value={create.folder} onChange={e => setCreate({...create, folder: e.target.value})}>
            <option value="">Select a folder</option>{legacy.map(folder => <option key={folder.name} value={folder.name}>{folder.name} ({folder.products} products)</option>)}
          </select><span className="field-help">Existing products in this folder become visible to assigned employees. Review the contents before registering.</span></label> :
            <label>Folder name<input aria-label="Folder name" required maxLength={64} value={create.folder}
              onChange={e => {setEditedFolder(true);setCreate({...create, folder: e.target.value});}} />
              <span className="field-help">Storage folder is permanent. The display name can change later.</span></label>}
        </div>
        <EmployeePicker employees={employees} value={create.employeeIds} onChange={employeeIds => setCreate({...create, employeeIds})} />
        <div className="form-footer"><button className="button primary" disabled={busy || users.isPending} type="submit">Create seller</button></div>
      </form>
    </Panel>
    <Panel title="Registered sellers">
      <ErrorNotice error={sellers.error} onRetry={() => void sellers.refetch()} />
      {sellers.isPending ? <Loading /> : <div className="table-scroll"><table>
        <thead><tr><th>Seller</th><th>Storage folder</th><th>Employees</th><th>Status</th><th>Action</th></tr></thead>
        <tbody>{sellers.data?.map(s => <tr key={s.id}><td>{s.name}</td><td><code>{s.folder}</code></td>
          <td>{(s.employeeIds || []).map(id => users.data?.find(u => u.id === id)?.name || "Unknown account").join(", ") || "Unassigned"}</td>
          <td>{s.active ? "Active" : "Archived"}</td><td><button className="button secondary small" onClick={() => {setSelected({...s});setError(null);}}>Manage</button></td></tr>)}</tbody>
      </table>{!sellers.data?.length && !sellers.error && <p className="muted">No registered sellers yet.</p>}</div>}
    </Panel>
    {selected && <Panel title={"Manage " + selected.name} action={<button className="button text" onClick={() => setSelected(null)}>Close</button>}>
      <form onSubmit={e => void save(e, true)}>
        <div className="form-grid">
          <label>Seller name<input required maxLength={100} value={selected.name} onChange={e => setSelected({...selected, name: e.target.value})} /></label>
          <label>Storage folder<input value={selected.folder} readOnly /></label>
          <label className="check-field"><input type="checkbox" checked={selected.active} onChange={e => setSelected({...selected, active: e.target.checked})} /> Active seller</label>
        </div>
        {!selected.active && <Notice>Archiving removes employee access, preserves all files and history, and requires unfinished jobs to be resolved first.</Notice>}
        <EmployeePicker employees={employees} value={selected.employeeIds || []} onChange={employeeIds => setSelected({...selected, employeeIds})} />
        <div className="form-footer"><button className="button primary" disabled={busy} type="submit">Save seller</button></div>
      </form>
    </Panel>}
    <Panel title="Seller activity">
      <ErrorNotice error={audit.error} />
      {audit.isPending ? <Loading /> : <div className="table-scroll"><table><thead><tr><th>Time</th><th>Seller</th><th>Action</th><th>Administrator</th></tr></thead>
        <tbody>{audit.data?.map(a => <tr key={a.id}><td>{new Date(a.at * 1000).toLocaleString()}</td>
          <td>{sellers.data?.find(s => s.id === a.seller_id)?.name || "Unknown seller"}</td><td>{a.action.replaceAll("_", " ")}</td><td>{users.data?.find(u => u.id === a.actor_id)?.name || "Unknown account"}</td></tr>)}</tbody>
      </table></div>}
    </Panel>
  </>;
}
