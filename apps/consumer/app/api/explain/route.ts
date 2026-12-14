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
      signal: AbortSignal.timeout(60_000),
    });

    const text = await upstream.text();

    if (!upstream.ok) {
      // Do not forward upstream error bodies to the browser.
      console.error(`Explain upstream failed: ${upstream.status} ${text}`);
      return NextResponse.json(
        { detail: "Unable to generate an explanation right now." },
        { status: upstream.status === 429 ? 429 : 502 }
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
