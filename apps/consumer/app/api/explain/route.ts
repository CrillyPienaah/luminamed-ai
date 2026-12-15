import { NextResponse } from "next/server";

/**
 * Server-side proxy to the LuminaMed API.
 *
 * The backend now requires an X-API-Key. A browser bundle cannot hold that
 * secret, so the request is made here instead: LUMINAMED_API_KEY is read from
 * the server environment and never reaches the client.
 */

const API_URL =
  process.env.LUMINAMED_API_URL ??
  process.env.NEXT_PUBLIC_API_URL ??
  "https://luminamed-ai-production.up.railway.app";

const API_KEY = process.env.LUMINAMED_API_KEY;

// The upstream makes two model calls. Measured against production it took
// ~250s before those calls were parallelised and should now be roughly half
// that, but a cold container or a slow model response still pushes well past
// a minute. The previous 60s abort meant the proxy gave up on work that was
// going to succeed, and the patient saw "could not reach the service" for a
// request that was merely slow.
const UPSTREAM_TIMEOUT_MS = Number(
  process.env.LUMINAMED_UPSTREAM_TIMEOUT_MS ?? 240_000
);

// Node must be allowed to hold the request open for at least as long.
export const maxDuration = 300;

export async function POST(request: Request) {
  if (!API_KEY) {
    console.error("LUMINAMED_API_KEY is not configured");
    return NextResponse.json(
      { detail: "Server is not configured to reach the explanation service." },
      { status: 503 }
    );
  }

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ detail: "Invalid request body." }, { status: 400 });
  }

  try {
    const upstream = await fetch(`${API_URL}/v1/explain`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": API_KEY,
      },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
    });

    const text = await upstream.text();

    if (!upstream.ok) {
      // Do not forward upstream error bodies to the browser.
      console.error(`Explain upstream failed: ${upstream.status} ${text}`);

      // "Try again later" and "this is broken" call for different actions
      // from the reader. Collapsing both into one message leaves someone
      // waiting on a result that a retry in an hour would have produced.
      if (upstream.status === 429) {
        return NextResponse.json(
          {
            detail:
              "The explanation service is busy right now. Please try again " +
              "in a little while - your report has not been lost.",
          },
          { status: 429 }
        );
      }

      return NextResponse.json(
        { detail: "Unable to generate an explanation right now." },
        { status: 502 }
      );
    }

    return new NextResponse(text, {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  } catch (error) {
    console.error("Explain proxy error", error);
    return NextResponse.json(
      { detail: "Could not reach the explanation service." },
      { status: 502 }
    );
  }
}
