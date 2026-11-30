import { NextRequest, NextResponse } from 'next/server';
import { getPythonBackendUrl, getBackendForwardHeaders } from '@/lib/backendUrl';

/**
 * Read-only proxy for the shipped skill catalog.
 *
 * The MCP port is a different origin from this server, so the browser cannot
 * fetch the catalog directly. This route reads it from the Python backend.
 */
export async function GET(request: NextRequest) {
  const url = `${getPythonBackendUrl()}/api/skills/catalog/index.json`;

  try {
    const upstream = await fetch(url, {
      method: 'GET',
      headers: getBackendForwardHeaders(request, { accept: 'application/json' }),
      cache: 'no-store',
    });

    const data = await upstream.json();
    return NextResponse.json(data, { status: upstream.status });
  } catch (error) {
    console.error('Error proxying to Python backend (GET /api/skills/catalog/index.json):', error);
    return NextResponse.json({ error: 'Failed to fetch skill catalog' }, { status: 500 });
  }
}
