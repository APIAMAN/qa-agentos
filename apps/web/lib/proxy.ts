/**
 * Forwards a browser request to the API. The address is read when the server runs, so one Docker
 * image works in every environment. NEXT_PUBLIC_API_URL is the old name, read by key so the build
 * does not inline it.
 *
 * Both bodies are streamed: uploads have no size limit of their own here, and live events are passed
 * on as they arrive.
 */
const REQUEST_HEADERS_TO_DROP = ["host", "connection", "keep-alive", "transfer-encoding", "content-length", "upgrade", "expect"];
const RESPONSE_HEADERS_TO_DROP = ["connection", "keep-alive", "transfer-encoding"];

export async function proxyToApi(request: Request): Promise<Response> {
  const base = process.env["API_INTERNAL_URL"] || process.env["NEXT_PUBLIC_API_URL"] || "http://localhost:8000";
  const { pathname, search } = new URL(request.url);

  const headers = new Headers(request.headers);
  REQUEST_HEADERS_TO_DROP.forEach((name) => headers.delete(name));
  headers.set("accept-encoding", "identity"); // the body is passed on as it is

  const init: RequestInit & { duplex: "half" } = {
    method: request.method,
    headers,
    body: request.body,
    duplex: "half",
    redirect: "manual",
    cache: "no-store",
    signal: request.signal, // closing the page also closes the API connection
  };

  let upstream: Response;
  try {
    upstream = await fetch(base.replace(/\/+$/, "") + pathname + search, init);
  } catch (err) {
    if (!request.signal.aborted) console.error(`API request failed: ${request.method} ${pathname}`, err);
    return Response.json({ error: { code: "API_UNREACHABLE", message: "Can't reach the QA AgentOS API.", details: null } }, { status: 502 });
  }

  const responseHeaders = new Headers(upstream.headers);
  RESPONSE_HEADERS_TO_DROP.forEach((name) => responseHeaders.delete(name));
  if (upstream.headers.get("content-type")?.startsWith("text/event-stream")) {
    // Without no-transform Next.js gzips the stream, which holds events back until its buffer fills.
    responseHeaders.set("cache-control", "no-cache, no-transform");
  }
  return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers: responseHeaders });
}
