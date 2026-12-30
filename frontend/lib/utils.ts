import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatBytes(bytes: number): string {
  if (bytes === 0) return "0 B";
  const k = 1024;
  const units = ["B", "KB", "MB", "GB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(k)));
  return `${(bytes / k ** i).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function statusColorClasses(status: string): string {
  switch (status.toLowerCase()) {
    case "completed":
    case "passed":
    case "approved":
    case "indexed":
    case "created":
    case "ok":
    case "applied":
      return "bg-emerald-500/10 text-emerald-400 border-emerald-500/20";
    case "failed":
    case "rejected":
    case "blocked":
    case "critical":
    case "timed_out":
    case "error":
      return "bg-red-500/10 text-red-400 border-red-500/20";
    case "running":
    case "indexing":
    case "pending":
    case "in_progress":
      return "bg-blue-500/10 text-blue-400 border-blue-500/20";
    case "needs_review":
    case "needs_clarification":
    case "changes_requested":
    case "partial":
    case "invalidated":
    case "environment_error":
    case "high":
      return "bg-amber-500/10 text-amber-400 border-amber-500/20";
    default:
      return "bg-zinc-500/10 text-zinc-400 border-zinc-500/20";
  }
}
