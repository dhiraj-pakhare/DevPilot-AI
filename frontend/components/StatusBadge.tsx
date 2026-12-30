import { cn, statusColorClasses } from "@/lib/utils";

interface StatusBadgeProps {
  status: string | null | undefined;
  className?: string;
}

export function StatusBadge({ status, className }: StatusBadgeProps) {
  const label = status || "unknown";
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-md border px-2 py-0.5 font-mono text-[11px] font-medium tracking-tight",
        statusColorClasses(label),
        className
      )}
    >
      {label.replaceAll("_", " ")}
    </span>
  );
}
