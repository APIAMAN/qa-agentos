/** A failed API call, with the server's own message when it sent one. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string | null = null,
    readonly details: unknown = null
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** Shown when no response arrived at all (`status` 0). */
export const UNREACHABLE_MESSAGE = "Can't reach the QA AgentOS API. Check that it is running, then try again.";

/** Reads both error formats: `{error: {code, message}}` and FastAPI's `{detail}` (text or a list). */
export async function toApiError(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => null);
  const code = typeof body?.error?.code === "string" ? body.error.code : null;
  const detail = Array.isArray(body?.detail) ? body.detail[0]?.msg : body?.detail;
  if (code === "API_UNREACHABLE") return new ApiError(UNREACHABLE_MESSAGE, res.status, code);
  const message = body?.error?.message ?? detail;
  if (typeof message === "string" && message) return new ApiError(message, res.status, code, body?.error?.details ?? null);
  // No readable body. Gateways answer 502-504 when the API is down; 500 is the API itself failing.
  if (res.status >= 502 && res.status <= 504) return new ApiError(UNREACHABLE_MESSAGE, res.status, code);
  return new ApiError(res.status >= 500 ? `The API failed with an internal error (${res.status}).` : `Request failed (${res.status}).`, res.status, code);
}

/** Parsed body of a successful response; throws `ApiError` otherwise. */
export async function readJson<T>(res: Response): Promise<T> {
  if (!res.ok) throw await toApiError(res);
  return (await res.json()) as T;
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof TypeError) return UNREACHABLE_MESSAGE; // fetch() rejects with TypeError when offline
  return err instanceof Error && err.message ? err.message : "Something went wrong.";
}
