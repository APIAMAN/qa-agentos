import type { ComponentProps } from "react";
import { cn } from "@/lib/cn";

/** Scrolls sideways inside its own area on small screens. `label` names the table for screen readers. */
export function Table({ label, className, ...props }: ComponentProps<"table"> & { label: string }) {
  return (
    <div role="region" aria-label={label} tabIndex={0} className="relative overflow-x-auto">
      <table aria-label={label} className={cn("w-full border-collapse text-left", className)} {...props} />
    </div>
  );
}

export function Th({ numeric, className, ...props }: ComponentProps<"th"> & { numeric?: boolean }) {
  return (
    <th
      scope="col"
      className={cn("h-10 whitespace-nowrap border-b border-line bg-canvas px-4 text-sm font-medium text-ink-secondary", numeric && "text-right", className)}
      {...props}
    />
  );
}

export function Td({ numeric, className, ...props }: ComponentProps<"td"> & { numeric?: boolean }) {
  return <td className={cn("h-11 border-b border-line px-4 py-2", numeric && "text-right tabular-nums", className)} {...props} />;
}
