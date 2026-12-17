import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Link,
  NavLink,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import {
  Boxes,
  CircleHelp,
  Images,
  LayoutDashboard,
  Layers3,
  LogOut,
  Menu,
  Play,
  Settings,
  Sparkles,
  Users,
  Store,
  UserRound,
  X,
} from "lucide-react";
import { useSession } from "./context";
import { ConnectionScreen } from "./components/Connection";
import { OutputSwitcher } from "./components/OutputSwitcher";
import { Dashboard } from "./pages/Dashboard";
import { AsinDetail, AsinsPage } from "./pages/Asins";
import { GenerationPage } from "./pages/Generation";
import { ImagesPage } from "./pages/Images";
import { WatermarkPage } from "./pages/Watermark";
import { SettingsPage } from "./pages/Settings";
import { HelpPage } from "./pages/Help";
import { AccountPage, UsersPage } from "./pages/Users";
import { ErrorNotice, Loading } from "./components/Common";
import { SellersPage } from "./pages/Sellers";
import type { OutputFolders, User } from "./types";

const navigation = [
  { path: "/dashboard", label: "Overview", icon: LayoutDashboard },
  { path: "/asins", label: "ASIN workspace", icon: Boxes },
  { path: "/generation", label: "Generation", icon: Play },
  { path: "/images", label: "Image library", icon: Images },
  { path: "/watermark", label: "Watermark checks", icon: Sparkles },
  { path: "/sellers", label: "Seller management", icon: Store, admin: true },
  { path: "/settings", label: "Settings", icon: Settings, admin: true },
  { path: "/users", label: "User management", icon: Users, admin: true },
  { path: "/account", label: "My account", icon: UserRound },
  { path: "/help", label: "Operator guide", icon: CircleHelp },
];

export default function App() {
  const { connection, connect, api, output, setOutput } = useSession();
  const [logoutError, setLogoutError] = useState<unknown>();
  const [signingOut, setSigningOut] = useState(false);
  const account = useQuery({
    queryKey: [api?.key, "auth-me"],
    queryFn: ({ signal }) => api!.get<User>("/api/auth/me", signal),
    enabled: Boolean(api),
    retry: false,
    staleTime: 0,
    refetchInterval: 60000,
  });
  const employee = account.data?.role === "employee" && !account.data.mustChangePassword;
  const folders = useQuery({
    queryKey: [api?.key, "/api/outputs"],
    queryFn: ({ signal }) => api!.get<OutputFolders>("/api/outputs", signal),
    enabled: Boolean(api && employee),
    retry: false,
    refetchInterval: 5000,
    staleTime: 0,
  });
  const available = (folders.data?.details || []).filter(f => f.available !== false && f.active !== false);
  const selected = available.some(f => f.name === output);
  useEffect(() => {
    if (employee && folders.data && !folders.error && !selected) {
      setOutput(available[0]?.name || "");
    }
  }, [employee, folders.data, folders.error, output, selected]);
  async function logout() {
    if (!api || signingOut) return;
    setSigningOut(true); setLogoutError(null);
    try {
      await api.post("/api/auth/logout", {});
      connect(null);
    } catch (e) {
      setLogoutError(e);
    } finally {
      setSigningOut(false);
    }
  }
  const [open, setOpen] = useState(false);
  const [mobile, setMobile] = useState(
    () => window.matchMedia("(max-width: 760px)").matches,
  );
  const sidebar = useRef<HTMLElement>(null),
    menuButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const media = window.matchMedia("(max-width: 760px)");
    const change = () => {
      setMobile(media.matches);
      if (!media.matches) setOpen(false);
    };
    media.addEventListener("change", change);
    return () => media.removeEventListener("change", change);
  }, []);
  const location = useLocation();
  const navigate = useNavigate();
  const previousOutput = useRef(output);
  useEffect(() => {
    if (previousOutput.current !== output) {
      previousOutput.current = output;
      if (location.search || location.pathname.startsWith("/asins/")) {
        navigate(location.pathname.startsWith("/asins/") ? "/asins" : location.pathname, {replace:true});
      }
    }
  }, [output, location.pathname, location.search, navigate]);
  useEffect(() => {
    setOpen(false);
    window.scrollTo?.(0, 0);
  }, [location.pathname]);
  useEffect(() => {
    if (!open || !mobile) return;
    const focusable = () =>
      Array.from(
        sidebar.current?.querySelectorAll<HTMLElement>(
          "a[href], button:not([disabled])",
        ) || [],
      );
    focusable()[0]?.focus();
    const oldOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const key = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
      if (event.key === "Tab") {
        const items = focusable(),
          first = items[0],
          last = items[items.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last?.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first?.focus();
        }
      }
    };
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("keydown", key);
      document.body.style.overflow = oldOverflow;
      menuButton.current?.focus();
    };
  }, [open, mobile]);
  if (!connection) return <ConnectionScreen />;
  if (account.isPending) return <main className="connection-page"><Loading label="Checking your session" /></main>;
  if (!account.data || account.error) return <main className="connection-page"><section className="connection-card">
    <h2>Unable to verify your session</h2>
    <ErrorNotice error={account.error} onRetry={() => void account.refetch()} />
    <button className="button secondary" onClick={() => connect(null)}>Return to sign in</button>
  </section></main>;
  const user = account.data;
  if (user.mustChangePassword) return <div className="workspace">
    <header className="topbar"><strong>Amazon image workspace</strong><button className="button secondary" disabled={signingOut} onClick={() => void logout()}>Sign out</button></header>
    <main className="main-content"><ErrorNotice error={logoutError} /><AccountPage user={user} /></main>
  </div>;
  const admin = user.role === "admin";
  const sellerReady = admin || (!folders.error && selected);
  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      {open && (
        <button
          className="nav-backdrop"
          onClick={() => setOpen(false)}
          aria-label="Close navigation"
        />
      )}
      <aside
        ref={sidebar}
        id="main-navigation"
        role={mobile ? "dialog" : undefined}
        aria-label="Workspace navigation"
        aria-modal={mobile && open ? true : undefined}
        aria-hidden={mobile && !open ? true : undefined}
        className={`sidebar ${open ? "open" : ""}`}
      >
        <Link to="/dashboard" className="brand">
          <span className="brand-icon">
            <Layers3 size={23} />
          </span>
          <span>
            Image Studio<small>AMAZON AUTOMATION</small>
          </span>
        </Link>
        <button
          className="icon-button mobile-only nav-close"
          onClick={() => setOpen(false)}
          aria-label="Close navigation"
        >
          <X />
        </button>
        <p className="nav-label">WORKSPACE</p>
        <nav aria-label="Main navigation">
          {navigation.filter(item => admin || !item.admin).map((item) => (
            <NavLink
              key={item.path}
              to={item.path}
              className={({ isActive }) =>
                `nav-link ${isActive ? "current" : ""}`
              }
            >
              <item.icon size={19} />
              <span>{item.label}</span>
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="provider-card">
            <Sparkles size={18} />
            <div>
              <strong>Image provider</strong>
              <p>Configured in server settings</p>
            </div>
          </div>
          <p className="small-text muted">
            Create with references.
            <br />
            Publish after review.
          </p>
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <div className="row">
            <button
              ref={menuButton}
              className="icon-button mobile-only"
              onClick={() => setOpen(!open)}
              aria-label="Open navigation"
              aria-controls="main-navigation"
              aria-expanded={open}
            >
              <Menu size={22} />
            </button>
            <span className="topbar-title">Product image workspace</span>
          </div>
          <div className="row">
            <OutputSwitcher admin={admin} />
            <span className="endpoint" title={user.username}>{user.name}</span>
            <span className="endpoint" title={connection.url}>
              {connection.url.replace(/^https?:\/\//, "")}
            </span>
            <button
              className="icon-button"
              onClick={() => void logout()}
              disabled={signingOut}
              aria-label="Sign out"
              title="Sign out"
            >
              <LogOut size={17} />
            </button>
          </div>
        </header>
        <main id="main-content" className="main-content">
          <ErrorNotice error={logoutError} />
          {!sellerReady && location.pathname !== "/account" ? (
            <section className="panel">
              <h2>{folders.isPending ? "Loading assigned sellers" : folders.error ? "Unable to load sellers" : available.length ? "Selecting seller" : folders.data?.details?.length ? "Assigned seller folder unavailable" : "No sellers assigned"}</h2>
              <ErrorNotice error={folders.error} onRetry={() => void folders.refetch()} />
              {!folders.isPending && !folders.error && !available.length && <p>Ask your administrator to assign an active seller to your account. You cannot access unassigned product data.</p>}
              <Link to="/account" className="button secondary">My account</Link>
            </section>
          ) : <Routes key={output}>
            <Route path="/" element={<Navigate to="/dashboard" replace />} />
            <Route path="/dashboard" element={<Dashboard admin={admin} />} />
            <Route path="/asins" element={<AsinsPage />} />
            <Route path="/asins/:asin" element={<AsinDetail />} />
            <Route path="/generation" element={<GenerationPage admin={admin} />} />
            <Route path="/images" element={<ImagesPage />} />
            <Route path="/watermark" element={<WatermarkPage admin={admin} />} />
            <Route path="/sellers" element={admin ? <SellersPage /> : <Navigate to="/dashboard" replace />} />
            <Route path="/settings" element={admin ? <SettingsPage /> : <Navigate to="/dashboard" replace />} />
            <Route path="/users" element={admin ? <UsersPage current={user} /> : <Navigate to="/dashboard" replace />} />
            <Route path="/account" element={<AccountPage user={user} />} />
            <Route path="/help" element={<HelpPage />} />
            <Route
              path="*"
              element={
                <div className="empty">
                  <h1>Page not found</h1>
                  <Link to="/dashboard" className="button primary">
                    Return to overview
                  </Link>
                </div>
              }
            />
          </Routes>}
          <footer className="page-footer">
            Gemini image workflow{" "}
            <span>
              Reference accuracy and final approval remain visible at every
              step.
            </span>
          </footer>
        </main>
      </div>
    </div>
  );
}
