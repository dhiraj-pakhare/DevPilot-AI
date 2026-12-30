"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import {
  Activity,
  FolderGit2,
  GitPullRequest,
  LayoutDashboard,
  ListTodo,
  Settings,
  Terminal,
} from "lucide-react";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { HealthResponse, LLMHealthResponse } from "@/types/api";

const NAV_ITEMS = [
  { href: "/", label: "Dashboard", icon: LayoutDashboard },
  { href: "/repositories", label: "Repositories", icon: FolderGit2 },
  { href: "/tasks", label: "Tasks", icon: ListTodo },
  { href: "/executions", label: "Executions", icon: Activity },
  { href: "/pull-requests", label: "Pull Requests", icon: GitPullRequest },
  { href: "/settings", label: "Settings", icon: Settings },
];

function pageTitle(pathname: string): string {
  if (pathname === "/") return "Dashboard";
  if (pathname.startsWith("/repositories/")) return "Repository Detail";
  if (pathname.startsWith("/repositories")) return "Repositories";
  if (pathname.startsWith("/tasks")) return "Tasks";
  if (pathname.startsWith("/executions/")) return "Execution Workspace";
  if (pathname.startsWith("/executions")) return "Executions";
  if (pathname.startsWith("/pull-requests")) return "Pull Requests";
  if (pathname.startsWith("/settings")) return "Settings";
  return "DevPilot AI";
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [llm, setLlm] = useState<LLMHealthResponse | null>(null);
  const [backendOffline, setBackendOffline] = useState(false);

  useEffect(() => {
    let active = true;
    Promise.allSettled([api.health(), api.llmHealth()]).then(([hRes, lRes]) => {
      if (!active) return;
      if (hRes.status === "fulfilled") {
        setHealth(hRes.value);
        setBackendOffline(false);
      } else {
        setHealth(null);
        setBackendOffline(true);
      }
      if (lRes.status === "fulfilled") {
        setLlm(lRes.value);
      } else {
        setLlm(null);
      }
    });
    return () => {
      active = false;
    };
  }, [pathname]);

  return (
    <div className="flex min-h-screen bg-canvas text-text-primary">
      <aside className="hidden w-56 shrink-0 border-r border-border bg-surface md:flex md:flex-col">
        <div className="flex h-14 items-center gap-2.5 border-b border-border px-4">
          <div className="flex h-7 w-7 items-center justify-center rounded border border-border bg-panel text-accent">
            <Terminal className="h-4 w-4" />
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold tracking-tight">DevPilot AI</div>
            <div className="font-mono text-[10px] text-text-muted">Autonomous Engineer</div>
          </div>
        </div>

        <nav className="flex-1 space-y-0.5 p-2.5">
          {NAV_ITEMS.map(({ href, label, icon: Icon }) => {
            const active = href === "/" ? pathname === "/" : pathname.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                className={cn(
                  "flex items-center gap-2.5 rounded-md px-3 py-2 text-sm transition-colors",
                  active
                    ? "bg-panel text-text-primary border border-border"
                    : "text-text-secondary hover:bg-panel/60 hover:text-text-primary border border-transparent"
                )}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span>{label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="border-t border-border p-3 font-mono text-[11px] text-text-muted">
          Local macOS execution
          <div className="mt-0.5 text-text-secondary">
            {health ? `API v${health.version}` : backendOffline ? "API offline" : "Connecting..."}
          </div>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 items-center justify-between border-b border-border bg-surface px-5">
          <h1 className="text-sm font-semibold tracking-tight text-text-primary">
            {pageTitle(pathname)}
          </h1>

          <div className="flex items-center gap-3 font-mono text-[11px]">
            <div className="flex items-center gap-1.5 rounded-md border border-border bg-panel px-2.5 py-1">
              <span
                className={cn(
                  "h-1.5 w-1.5 rounded-full",
                  health ? "bg-emerald-400" : backendOffline ? "bg-red-400" : "bg-zinc-500"
                )}
              />
              <span className="text-text-secondary">
                {health ? "Backend Online" : backendOffline ? "Backend Offline" : "Checking..."}
              </span>
            </div>

            {llm && (
              <div className="hidden items-center gap-1.5 rounded-md border border-border bg-panel px-2.5 py-1 sm:flex">
                <span
                  className={cn(
                    "h-1.5 w-1.5 rounded-full",
                    llm.available ? "bg-emerald-400" : "bg-amber-400"
                  )}
                />
                <span className="text-text-secondary">
                  {llm.configured_provider}: {llm.selected_model || "unset"}
                </span>
              </div>
            )}
          </div>
        </header>

        <main className="mx-auto w-full max-w-7xl flex-1 p-5 md:p-6">{children}</main>
      </div>
    </div>
  );
}
