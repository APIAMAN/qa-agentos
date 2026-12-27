"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import { cn } from "@/lib/cn";
import { IconButton } from "./Button";

const LAYOUT = {
  center: "m-auto max-h-[85vh] w-[calc(100%-2rem)] max-w-lg rounded-xl border border-line",
  wide: "m-auto max-h-[85vh] w-[calc(100%-2rem)] max-w-4xl rounded-xl border border-line",
  // Left-hand drawer, used for navigation on small screens.
  drawer: "m-0 h-dvh max-h-none w-72 max-w-[85vw] border-r border-line",
};

/**
 * Modal built on the native `<dialog>`: the browser keeps focus inside, closes it on Escape and
 * returns focus to the control that opened it.
 */
export function Dialog({
  open,
  onClose,
  title,
  layout = "center",
  footer,
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  layout?: keyof typeof LAYOUT;
  footer?: ReactNode;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onClose={onClose}
      onClick={(e) => {
        if (e.target === ref.current) onClose(); // the backdrop, not the content
      }}
      className={cn("bg-surface p-0 text-ink shadow-overlay", LAYOUT[layout])}
    >
      {open && (
        <div className="flex h-full max-h-[inherit] flex-col">
          <div className="flex items-center justify-between gap-4 border-b border-line py-2 pl-4 pr-2">
            <h2 id={titleId} className="truncate text-lg font-semibold">
              {title}
            </h2>
            <IconButton label="Close" onClick={onClose}>
              <X className="h-4 w-4" />
            </IconButton>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-4">{children}</div>
          {footer && <div className="flex justify-end gap-2 border-t border-line px-4 py-3">{footer}</div>}
        </div>
      )}
    </dialog>
  );
}
