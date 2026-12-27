import type { ReactNode } from "react";
import { Table, Td, Th } from "@/components/ui/Table";

export interface Column<T> {
  header: string;
  cell: (row: T) => ReactNode;
  numeric?: boolean;
}

/** Small read-only table. Empty cells show a dash. */
export function DataTable<T>({ label, columns, rows, empty }: { label: string; columns: Column<T>[]; rows: T[]; empty: string }) {
  if (rows.length === 0) return <p className="p-4 text-ink-secondary">{empty}</p>;
  return (
    <Table label={label}>
      <thead>
        <tr>
          {columns.map((c) => (
            <Th key={c.header} numeric={c.numeric}>
              {c.header}
            </Th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={i}>
            {columns.map((c) => (
              <Td key={c.header} numeric={c.numeric} className="min-w-24 max-w-md break-words align-top">
                {c.cell(row) ?? "—"}
              </Td>
            ))}
          </tr>
        ))}
      </tbody>
    </Table>
  );
}
