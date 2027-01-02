import type { JsonSchema } from "./types";

export type FormValue = string | boolean | string[];
export type FormValues = Record<string, FormValue>;
export type FieldKind = "enum" | "multi" | "boolean" | "number" | "text" | "multiline" | "json";

/** Which control fits a schema property. Anything without its own control is entered as JSON. */
export function fieldKind(key: string, schema: JsonSchema): FieldKind {
  const type = Array.isArray(schema.type) ? schema.type.find((t) => t !== "null") : schema.type;
  if (schema.enum) return "enum";
  if (type === "array" && schema.items?.enum) return "multi";
  if (type === "boolean") return "boolean";
  if (type === "number" || type === "integer") return "number";
  if (type === "string") return ["requirements", "context", "specification", "description", "instructions"].includes(key) ? "multiline" : "text";
  return "json";
}

export function initialValues(schema: JsonSchema | null): FormValues {
  const values: FormValues = {};
  for (const [key, field] of Object.entries(schema?.properties ?? {})) {
    const kind = fieldKind(key, field);
    if (kind === "multi") values[key] = Array.isArray(field.default) ? field.default.map(String) : [];
    else if (kind === "boolean") values[key] = field.default === true;
    else if (field.default === undefined) values[key] = "";
    else values[key] = kind === "json" ? JSON.stringify(field.default) : String(field.default);
  }
  return values;
}

/** Turns the form into the run input. Empty optional fields are left out; the API checks the rest. */
export function buildInput(schema: JsonSchema | null, values: FormValues): { input: Record<string, unknown>; errors: Record<string, string> } {
  const input: Record<string, unknown> = {};
  const errors: Record<string, string> = {};
  for (const [key, field] of Object.entries(schema?.properties ?? {})) {
    const value = values[key];
    const empty = value === undefined || (typeof value !== "boolean" && value.length === 0) || (typeof value === "string" && !value.trim());
    if (empty) {
      if (schema?.required?.includes(key)) errors[key] = "This field is required.";
      continue;
    }
    const kind = fieldKind(key, field);
    if (kind === "number") {
      input[key] = Number(value);
      if (Number.isNaN(input[key])) errors[key] = "Enter a number.";
    } else if (kind === "json") {
      try {
        input[key] = JSON.parse(String(value));
      } catch {
        errors[key] = "This is not valid JSON.";
      }
    } else {
      input[key] = value;
    }
  }
  // Of several alternatives, the first is the one the form asks for.
  const alternatives = schema?.oneOf?.map((option) => option.required ?? []) ?? [];
  if (alternatives.length > 0 && !alternatives.some((keys) => keys.every((key) => key in input || key in errors))) {
    for (const key of alternatives[0]) errors[key] = "This field is required.";
  }
  return { input, errors };
}

export function orderedProperties(schema: JsonSchema | null): [string, JsonSchema][] {
  const order = schema?.["x-order"] ?? [];
  const position = (key: string) => (order.includes(key) ? order.indexOf(key) : order.length);
  return Object.entries(schema?.properties ?? {}).sort(([a], [b]) => position(a) - position(b));
}

/** Required in the form: always, or as part of the first alternative. */
export function isRequired(schema: JsonSchema | null, key: string): boolean {
  return Boolean(schema?.required?.includes(key) || schema?.oneOf?.[0]?.required?.includes(key));
}

/** Field errors from the API's 422 answer, whose details are `{path, message}` entries. */
export function serverFieldErrors(details: unknown, schema: JsonSchema | null): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!Array.isArray(details)) return errors;
  for (const item of details as { path?: unknown; message?: unknown }[]) {
    const key = String(item?.path ?? "").split(/[^\w-]+/).find((part) => part && schema?.properties?.[part]);
    if (key && typeof item.message === "string") errors[key] = item.message;
  }
  return errors;
}

export function fieldLabel(key: string, schema: JsonSchema): string {
  if (schema.title) return schema.title;
  const words = key.replace(/_/g, " ").replace(/\bid\b/, "ID");
  return words.charAt(0).toUpperCase() + words.slice(1);
}
