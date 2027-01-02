"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Activity, Bot, Bug, CheckSquare, ChevronDown, Cpu, Crosshair, FileCode2, LayoutDashboard, ListChecks, LogOut, Menu, Package, Settings } from "lucide-react";
import { useAuth } from "@/components/auth/AuthContext";
import { useApiHealth } from "@/components/layout/useApiHealth";
import { Button, IconButton } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Alert } from "@/components/ui/Feedback";
import { Select } from "@/components/ui/Field";
import { UNREACHABLE_MESSAGE } from "@/lib/api";
import { cn } from "@/lib/cn";
import { shortId } from "@/lib/format";

const NAV_GROUPS = [
  {
    label: "Main",
    items: [
      { name: "Dashboard", href: "/", icon: LayoutDashboard },
      { name: "Runs", href: "/runs", icon: Activity },
      { name: "Bugs", href: "/bugs", icon: Bug },
      { name: "Approvals", href: "/approvals", icon: CheckSquare },
    ],
  },
  {
    label: "API testing",
    items: [
      { name: "Test targets", href: "/targets", icon: Crosshair },
      { name: "API descriptions", href: "/api-specs", icon: FileCode2 },
      { name: "Test suites", href: "/test-suites", icon: ListChecks },
    ],
  },
  {
    label: "Library",
    items: [
      { name: "Agents", href: "/agents", icon: Bot },
      { name: "Artifacts", href: "/artifacts", icon: Package },
    ],
  },
  {
    label: "System",
    items: [
      { name: "Models", href: "/models", icon: Cpu },
      { name: "Settings", href: "/settings", icon: Settings },
    ],
  },
];
const NAMES: Record<string, string> = {
  ...Object.fromEntries(NAV_GROUPS.flatMap((g) => g.items).map((i) => [i.href.slice(1), i.name])),
  new: "New run",
  report: "Report",
};

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

function Brand() {
  return (
    <Link href="/" className="flex items-center gap-2.5 rounded-md font-semibold tracking-tight">
      <span aria-hidden="true" className="rounded-md bg-accent p-1.5 text-white">
        <Bot className="h-4 w-4" />
      </span>
      QA AgentOS
    </Link>
  );
}

function Navigation({ pathname, onNavigate }: { pathname: string; onNavigate?: () => void }) {
  return (
    <nav aria-label="Main" className="space-y-6">
      {NAV_GROUPS.map((group) => (
        <div key={group.label}>
          <p className="px-3 pb-1.5 text-xs font-medium text-ink-muted">{group.label}</p>
          <ul className="space-y-0.5">
            {group.items.map(({ name, href, icon: Icon }) => {
              const active = isActive(pathname, href);
              return (
                <li key={href}>
                  <Link
                    href={href}
                    onClick={onNavigate}
                    aria-current={active ? "page" : undefined}
                    className={cn(
                      "flex h-9 items-center gap-2.5 rounded-md px-3 font-medium transition-colors",
                      active ? "bg-accent-soft text-accent-hover" : "text-ink-secondary hover:bg-subtle hover:text-ink"
                    )}
                  >
                    <Icon aria-hidden="true" className="h-4 w-4" />
                    {name}
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function ProjectSwitcher({ className }: { className?: string }) {
  const { projects, selectedProject, setSelectedProject } = useAuth();
  if (projects.length === 0) return null;
  return (
    <Select
      aria-label="Project"
      value={selectedProject?.id ?? ""}
      onChange={(e) => setSelectedProject(projects.find((p) => p.id === e.target.value) ?? null)}
      className={className}
    >
      {projects.map((p) => (
        <option key={p.id} value={p.id}>
          {p.name}
        </option>
      ))}
    </Select>
  );
}

function Breadcrumbs({ pathname }: { pathname: string }) {
  const segments = pathname.split("/").filter(Boolean);
  if (segments.length === 0) return <p className="truncate font-medium">Dashboard</p>;
  return (
    <nav aria-label="Breadcrumb" className="min-w-0">
      <ol className="flex min-w-0 items-center gap-2 text-ink-secondary">
        {segments.map((segment, i) => {
          const last = i === segments.length - 1;
          const name = NAMES[segment] ?? (segment.length > 20 ? shortId(segment) : segment);
          return (
            <li key={segment} className={cn("flex min-w-0 items-center gap-2", !last && "hidden sm:flex")}>
              {i > 0 && (
                <span aria-hidden="true" className="hidden text-ink-muted sm:inline">
                  /
                </span>
              )}
              {last ? (
                <span aria-current="page" className="truncate font-medium text-ink">
                  {name}
                </span>
              ) : (
                <Link href={`/${segments.slice(0, i + 1).join("/")}`} className="rounded hover:text-ink">
                  {name}
                </Link>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

function AccountMenu() {
  const { user, logout } = useAuth();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const name = user?.full_name || user?.email || "Account";

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      buttonRef.current?.focus();
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  return (
    <div
      ref={rootRef}
      className="relative"
      onBlur={(e) => {
        if (e.relatedTarget && !rootRef.current?.contains(e.relatedTarget)) setOpen(false);
      }}
    >
      <button
        ref={buttonRef}
        type="button"
        aria-expanded={open}
        aria-controls="account-menu"
        onClick={() => setOpen(!open)}
        className="flex h-9 items-center gap-2 rounded-md px-1.5 transition-colors hover:bg-subtle"
      >
        <span aria-hidden="true" className="flex h-7 w-7 items-center justify-center rounded-full bg-accent-soft text-xs font-semibold text-accent-hover">
          {name.charAt(0).toUpperCase()}
        </span>
        <span className="sr-only">Account: </span>
        <span className="sr-only font-medium lg:not-sr-only lg:max-w-40 lg:truncate">{name}</span>
        <ChevronDown aria-hidden="true" className="h-4 w-4 text-ink-muted" />
      </button>
      {open && (
        <div id="account-menu" className="absolute right-0 top-full z-20 mt-1 w-64 rounded-lg border border-line bg-surface shadow-overlay">
          {user && (
            <div className="border-b border-line px-4 py-3">
              <p className="truncate font-medium">{name}</p>
              <p className="truncate text-sm text-ink-secondary">{user.email}</p>
              <p className="text-sm capitalize text-ink-secondary">{user.role}</p>
            </div>
          )}
          <div className="p-1">
            <Button variant="ghost" onClick={logout} className="w-full justify-start px-3">
              <LogOut aria-hidden="true" className="h-4 w-4" />
              Sign out
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

export function ConsoleShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { health } = useApiHealth();
  const [menuOpen, setMenuOpen] = useState(false);

  return (
    <div className="flex min-h-screen">
      <a
        href="#main"
        className="sr-only z-30 rounded-md bg-accent px-4 py-2 font-medium text-white focus:not-sr-only focus:fixed focus:left-4 focus:top-3 focus:px-4 focus:py-2"
      >
        Skip to content
      </a>

      <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col overflow-y-auto border-r border-line bg-surface lg:flex">
        <div className="flex h-14 shrink-0 items-center px-5">
          <Brand />
        </div>
        <div className="flex-1 px-3 py-4">
          <Navigation pathname={pathname} />
        </div>
      </aside>

      <Dialog open={menuOpen} onClose={() => setMenuOpen(false)} title="Menu" layout="drawer">
        <div className="space-y-6">
          <ProjectSwitcher />
          <Navigation pathname={pathname} onNavigate={() => setMenuOpen(false)} />
        </div>
      </Dialog>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-10 flex h-14 shrink-0 items-center justify-between gap-4 border-b border-line bg-surface px-4 md:px-6">
          <div className="flex min-w-0 items-center gap-2">
            <IconButton label="Open menu" onClick={() => setMenuOpen(true)} className="lg:hidden">
              <Menu className="h-5 w-5" />
            </IconButton>
            <Breadcrumbs pathname={pathname} />
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <ProjectSwitcher className="hidden w-48 md:block" />
            <AccountMenu />
          </div>
        </header>

        <main id="main" tabIndex={-1} className="mx-auto w-full max-w-7xl flex-1 space-y-6 px-4 py-6 focus:outline-none md:px-8 md:py-8">
          {health === "unreachable" && (
            <Alert
              tone="danger"
              action={
                <Button size="sm" onClick={() => window.location.reload()}>
                  Reload page
                </Button>
              }
            >
              {UNREACHABLE_MESSAGE}
            </Alert>
          )}
          {children}
        </main>
      </div>
    </div>
  );
}
