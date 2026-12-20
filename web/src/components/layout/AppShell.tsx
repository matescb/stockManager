import { ReactNode, useEffect, useRef, useState } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import {
  BarChart3,
  Bell,
  BookOpen,
  Boxes,
  Check,
  ChevronDown,
  FolderKanban,
  Hammer,
  Info,
  LogOut,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Settings,
  ShoppingCart,
  User,
  Warehouse,
  X,
} from "lucide-react";
import { useIsMutating } from "@tanstack/react-query";
import { useAuth } from "@/lib/auth";
import { usePanelCollapse } from "@/lib/usePanelCollapse";
import { cn } from "@/lib/cn";
import Brand from "@/components/Brand";
import CommandPalette from "@/components/CommandPalette";
import { ScannerMenu, useGlobalScan } from "@/components/scanner/GlobalScan";
import ThemeToggle from "@/components/ThemeToggle";
import { useConfirm } from "@/components/ConfirmDialog";

type NavItem = { to: string; label: string; icon: typeof Boxes };

/**
 * Panel id for the sidebar's remembered collapse state. See
 * `lib/usePanelCollapse.ts` — the value is per workspace.
 */
const SIDEBAR_PANEL_ID = "sidebar";

const NAV: NavItem[] = [
  { to: "/parts",    label: "Parts",    icon: Boxes },
  { to: "/storage",  label: "Storage",  icon: Warehouse },
  { to: "/projects", label: "Projects", icon: FolderKanban },
  { to: "/orders",   label: "Orders",   icon: ShoppingCart },
  { to: "/builds",   label: "Builds",   icon: Hammer },
  { to: "/reports",  label: "Reports",  icon: BarChart3 },
  { to: "/sourcing/alerts", label: "Alerts", icon: Bell },
];

function pageTitleFor(pathname: string): string {
  // Strip leading slash, take the first segment, prettify.
  const seg = pathname.split("/").filter(Boolean)[0] ?? "";
  if (!seg) return "Home";
  if (seg === "settings") {
    const sub = pathname.split("/").filter(Boolean)[1] ?? "";
    if (sub === "account") return "Account";
    if (sub === "label-templates") return "Label templates";
    if (sub === "blank-stickers") return "Blank stickers";
    return "Workspace";
  }
  return seg.charAt(0).toUpperCase() + seg.slice(1);
}

export default function AppShell({ children }: { children: ReactNode }) {
  const { me, workspaceId, switchWorkspace, logout } = useAuth();
  const loc = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [userOpen, setUserOpen] = useState(false);
  // Collapsed is a `lg`-and-up concept only: below `lg` the sidebar is an
  // overlay drawer that is already fully hidden, and an icon rail there
  // would just be a second, worse drawer.
  const sidebar = usePanelCollapse(SIDEBAR_PANEL_ID);
  // A hand-scanner scan on any page opens what it names.
  useGlobalScan();

  // Close any drawer/menu on route change.
  useEffect(() => {
    setMobileOpen(false);
    setUserOpen(false);
  }, [loc.pathname]);

  return (
    <div className="min-h-full flex bg-bg text-text">
      <CommandPalette />
      <Sidebar
        mobileOpen={mobileOpen}
        onClose={() => setMobileOpen(false)}
        collapsed={sidebar.collapsed}
        onToggleCollapsed={sidebar.toggle}
      />

      <div className="flex-1 min-w-0 flex flex-col">
        <header className="sticky top-0 z-20 border-b border-border bg-panel/80 backdrop-blur">
          <div className="px-4 h-12 flex items-center gap-3">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              className="btn-ghost btn-sm lg:hidden"
              aria-label="Open menu"
            >
              <Menu size={16} />
            </button>

            <h1 className="text-sm font-semibold tracking-tight">
              {pageTitleFor(loc.pathname)}
            </h1>

            <div className="ml-auto flex items-center gap-2">
              <WorkspaceSwitcher
                workspaces={me?.workspaces ?? []}
                workspaceId={workspaceId}
                onSwitch={switchWorkspace}
              />
              <ScannerMenu />
              <ThemeToggle />
              <UserMenu
                open={userOpen}
                onToggle={() => setUserOpen(o => !o)}
                onLogout={logout}
                name={me?.user.name ?? ""}
              />
            </div>
          </div>
        </header>

        <main className="flex-1 px-4 py-4 min-w-0">{children}</main>
      </div>
    </div>
  );
}

/**
 * Workspace switcher (FE2-002).
 *
 * Pre-fix this was a bare `<select onChange>` which fired on every
 * keyboard arrow press, clobbering the user's session if they were
 * just exploring the dropdown. It also offered no chance to cancel
 * mid-mutation. Now:
 *
 *  - Clicks toggle a button-driven menu; only an explicit click on a
 *    target workspace triggers the switch.
 *  - If a mutation is in flight (`useIsMutating()`), we ask the user
 *    to confirm — switching mid-edit drops cache + redirects, which
 *    can throw away unsaved work.
 */
function WorkspaceSwitcher({
  workspaces,
  workspaceId,
  onSwitch,
}: {
  workspaces: { id: string; name: string }[];
  workspaceId: string | null;
  onSwitch: (id: string) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const confirm = useConfirm();
  const mutating = useIsMutating();
  const current = workspaces.find(w => w.id === workspaceId);

  // Close on outside click / Esc.
  useEffect(() => {
    if (!open) return;
    function onClick(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    document.addEventListener("mousedown", onClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  async function pick(id: string) {
    setOpen(false);
    if (id === workspaceId) return;
    if (mutating > 0) {
      const ok = await confirm({
        title: "Switch workspace?",
        message:
          "A save is in progress. Switching now will discard pending changes from this view.",
        confirmLabel: "Switch",
        severity: "warning",
      });
      if (!ok) return;
    }
    await onSwitch(id);
  }

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        className="btn-ghost btn-sm inline-flex items-center gap-1.5 max-w-[220px]"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Switch workspace"
      >
        <span className="truncate">{current?.name ?? "Workspace"}</span>
        <ChevronDown size={14} className={cn("transition-transform", open && "rotate-180")} />
      </button>
      {open && (
        <div
          className="absolute right-0 top-full mt-1 z-30 card p-1 min-w-[220px]"
          role="menu"
        >
          {workspaces.length === 0 && (
            <div className="px-3 py-1.5 text-xs text-muted">No workspaces.</div>
          )}
          {workspaces.map(w => (
            <button
              key={w.id}
              type="button"
              onClick={() => pick(w.id)}
              className="w-full flex items-center gap-2 px-3 py-1.5 rounded text-sm text-text hover:bg-panel2"
              role="menuitem"
            >
              <span className="flex-1 truncate text-left">{w.name}</span>
              {w.id === workspaceId && <Check size={14} className="text-accent" />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * One sidebar entry, in both shapes.
 *
 * Collapsed, the label is dropped from the layout at `lg` and up — so it
 * has to come back as an accessible name, or the icon rail would be a row
 * of unlabelled links to a screen reader. `title` gives the same string to
 * a pointer user as a tooltip. Below `lg` nothing is collapsed and the
 * `aria-label` simply repeats the visible text, which is harmless.
 */
function SidebarLink({
  to,
  label,
  icon: Icon,
  collapsed,
}: {
  to: string;
  label: string;
  icon: typeof Boxes;
  collapsed: boolean;
}) {
  return (
    <NavLink
      to={to}
      title={collapsed ? label : undefined}
      aria-label={collapsed ? label : undefined}
      className={({ isActive }) =>
        cn(
          "flex items-center gap-2.5 px-3 py-1.5 rounded-md text-sm transition-colors",
          collapsed && "lg:justify-center lg:gap-0 lg:px-0",
          isActive
            ? "bg-accent/15 text-accent"
            : "text-muted hover:text-text hover:bg-panel2",
        )
      }
    >
      <Icon size={16} />
      <span className={cn(collapsed && "lg:hidden")}>{label}</span>
    </NavLink>
  );
}

function Sidebar({
  mobileOpen,
  onClose,
  collapsed,
  onToggleCollapsed,
}: {
  mobileOpen: boolean;
  onClose: () => void;
  collapsed: boolean;
  onToggleCollapsed: () => void;
}) {
  return (
    <>
      {/* Mobile backdrop */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/50 lg:hidden"
          onClick={onClose}
          aria-hidden
        />
      )}

      <aside
        id="app-sidebar"
        className={cn(
          "fixed inset-y-0 left-0 z-40 w-60 shrink-0 border-r border-border bg-panel flex flex-col",
          "transition-transform duration-150",
          "lg:sticky lg:top-0 lg:h-screen lg:translate-x-0",
          // Every collapse class is `lg:`-prefixed: the mobile drawer keeps
          // its full 240px, so opening it while collapsed shows the normal
          // labelled menu rather than a 64px sliver of icons.
          collapsed && "lg:w-16",
          mobileOpen ? "translate-x-0" : "-translate-x-full"
        )}
        aria-label="Primary navigation"
      >
        <div
          className={cn(
            "h-12 px-4 flex items-center justify-between border-b border-border",
            collapsed && "lg:px-2 lg:justify-center",
          )}
        >
          <Link to="/parts" className={cn(collapsed && "lg:hidden")}><Brand /></Link>
          {/* The collapse toggle is the only chrome that survives into the
              collapsed rail, which is what keeps the state escapable
              without devtools.

              `aria-controls` names the whole `<aside>`, not just `<nav>`:
              collapsing hides the brand, the search label and the footer
              labels as well, so the nav alone would under-describe what
              the button does. */}
          <button
            type="button"
            onClick={onToggleCollapsed}
            className="btn-ghost btn-sm hidden lg:inline-flex"
            aria-expanded={!collapsed}
            aria-controls="app-sidebar"
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
          </button>
          <button
            type="button"
            onClick={onClose}
            className="btn-ghost btn-sm lg:hidden"
            aria-label="Close menu"
          >
            <X size={16} />
          </button>
        </div>

        <SearchTrigger collapsed={collapsed} />

        <nav className="flex-1 px-2 pt-1 space-y-0.5 overflow-y-auto">
          {NAV.map(item => (
            <SidebarLink
              key={item.to}
              to={item.to}
              label={item.label}
              icon={item.icon}
              collapsed={collapsed}
            />
          ))}
        </nav>

        <div className="px-2 py-2 border-t border-border space-y-0.5">
          <SidebarLink
            to="/settings/workspace"
            label="Settings"
            icon={Settings}
            collapsed={collapsed}
          />
          {/* The in-app manual (`docs/user/`, bundled at build time) and
              the build-identity page. Kept in the footer next to Settings
              rather than in NAV — they're reference surfaces, not part of
              the day-to-day workflow. */}
          <SidebarLink to="/help" label="Help" icon={BookOpen} collapsed={collapsed} />
          <SidebarLink to="/about" label="About" icon={Info} collapsed={collapsed} />
        </div>
      </aside>
    </>
  );
}

function SearchTrigger({ collapsed }: { collapsed: boolean }) {
  // The actual command palette lands in step 4; this is the trigger surface.
  return (
    <div className="px-2 pt-2 pb-1">
      <button
        type="button"
        onClick={() =>
          window.dispatchEvent(new CustomEvent("stockmgr:openCommandPalette"))
        }
        // Collapsed the visible text goes away at `lg`, so the name has to
        // be carried by the label instead of the "Search…" span. It repeats
        // that span verbatim, ellipsis included: below `lg` the text is
        // still on screen even while collapsed, and a name that dropped a
        // character would stop matching the visible label (WCAG 2.5.3).
        aria-label={collapsed ? "Search…" : undefined}
        title={collapsed ? "Search…" : undefined}
        className={cn(
          "w-full inline-flex items-center gap-2 rounded-md border border-border bg-bg px-3 py-1.5 text-left text-sm text-muted hover:bg-panel2 transition-colors",
          collapsed && "lg:justify-center lg:gap-0 lg:px-0",
        )}
      >
        <Search size={14} />
        <span className={cn("flex-1 truncate", collapsed && "lg:hidden")}>Search…</span>
        <span className={cn("kbd", collapsed && "lg:hidden")}>⌘K</span>
      </button>
    </div>
  );
}

function UserMenu({
  open,
  onToggle,
  onLogout,
  name,
}: {
  open: boolean;
  onToggle: () => void;
  onLogout: () => void;
  name: string;
}) {
  return (
    <div className="relative">
      <button
        type="button"
        onClick={onToggle}
        className="btn-ghost btn-sm"
        aria-haspopup="menu"
        aria-expanded={open}
      >
        <span className="hidden sm:inline max-w-[120px] truncate">{name}</span>
        <ChevronDown size={14} className={cn("transition-transform", open && "rotate-180")} />
      </button>
      {open && (
        <div
          className="absolute right-0 top-full mt-1 z-30 card p-1 min-w-[180px]"
          role="menu"
        >
          <Link
            to="/settings/account"
            className="flex items-center gap-2 px-3 py-1.5 rounded text-sm text-text hover:bg-panel2"
            role="menuitem"
          >
            <User size={14} />
            Account
          </Link>
          <button
            type="button"
            onClick={onLogout}
            className="w-full flex items-center gap-2 px-3 py-1.5 rounded text-sm text-text hover:bg-panel2"
            role="menuitem"
          >
            <LogOut size={14} />
            Log out
          </button>
        </div>
      )}
    </div>
  );
}
