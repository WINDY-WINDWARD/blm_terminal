/**
 * In-process WebSocket handler for /ws/market. Used by server.js
 * (dev) and any production server that wants to host the market
 * WS endpoint in the same Node process as the Next.js front-end.
 *
 * Protocol: see src/lib/marketWsRoute.ts (the TypeScript
 * implementation, which is what the test suite exercises). This
 * file is a 1:1 CommonJS translation of that module so server.js
 * can require() it without a TypeScript runtime.
 *
 * The test suite in src/__tests__/api/ws/market/route.test.ts
 * pins down the protocol behavior; this implementation is kept
 * in sync with the TypeScript version manually.
 */

const PYTHON_BACKEND_URL = process.env.PYTHON_BACKEND_URL || 'http://localhost:4455';
const SYMBOL_DATA_TTL_SECONDS = 60;
const CHANGE_RANGES_TTL_SECONDS = 300;
const CACHE_MAX_ENTRIES = 500;

const symbolDataCache = new Map();
const changeRangesCache = new Map();

function setCacheEntry(cache, key, value, ttlSeconds) {
  cache.set(key, { value, expiresAt: Date.now() + ttlSeconds * 1000 });
  while (cache.size > CACHE_MAX_ENTRIES) {
    const oldest = cache.keys().next();
    if (oldest.done) break;
    cache.delete(oldest.value);
  }
}

function isSymbolDataCacheable(v) {
  return v != null && typeof v.ltp === 'number' && v.ltp > 0;
}
function isChangeRangesCacheable(v) {
  return v != null && Object.values(v).some((x) => x != null);
}

function extractSymbolData(raw) {
  if (!raw) return null;
  const equity = raw.equityResponse && raw.equityResponse[0];
  if (!equity) return null;
  const ltp = (equity.orderBook && equity.orderBook.lastPrice) || (equity.tradeInfo && equity.tradeInfo.lastPrice) || 0;
  if (!ltp) return null;
  return {
    ltp,
    pChange: (equity.metaData && equity.metaData.pChange) || 0,
    yearHigh: equity.priceInfo && equity.priceInfo.yearHigh,
    yearLow: equity.priceInfo && equity.priceInfo.yearLow,
  };
}

async function fetchSymbolDataFromPython(symbol) {
  const url = `${PYTHON_BACKEND_URL}/api/markets/symbol-data?symbol=${encodeURIComponent(symbol)}`;
  const res = await fetch(url, {
    headers: { Accept: 'application/json' },
    signal: AbortSignal.timeout(20000),
  });
  if (!res.ok) throw new Error(`Python backend returned ${res.status}`);
  const body = await res.json();
  return extractSymbolData(body.data && body.data[symbol]);
}
async function fetchChangeRangesFromPython(symbol) {
  const url = `${PYTHON_BACKEND_URL}/api/markets/change-ranges?symbol=${encodeURIComponent(symbol)}`;
  const res = await fetch(url, {
    headers: { Accept: 'application/json' },
    signal: AbortSignal.timeout(20000),
  });
  if (!res.ok) throw new Error(`Python backend returned ${res.status}`);
  const body = await res.json();
  return (body.data && body.data[symbol]) || null;
}

async function fetchSymbolData(symbol) {
  const sym = symbol.toUpperCase();
  const cacheKey = `symbol-data:${sym}`;
  const cached = symbolDataCache.get(cacheKey);
  if (cached && cached.expiresAt > Date.now()) return cached.value;

  try {
    const value = await fetchSymbolDataFromPython(sym);
    if (isSymbolDataCacheable(value)) {
      setCacheEntry(symbolDataCache, cacheKey, value, SYMBOL_DATA_TTL_SECONDS);
      return value;
    }
  } catch (err) {
    console.warn(`[marketWsJs] symbol-data Python failed for ${sym}: ${err && err.message}`);
  }

  return null;
}

async function fetchChangeRanges(symbol) {
  const sym = symbol.toUpperCase();
  const cacheKey = `change-ranges:${sym}`;
  const cached = changeRangesCache.get(cacheKey);
  if (cached && cached.expiresAt > Date.now()) return cached.value;

  try {
    const value = await fetchChangeRangesFromPython(sym);
    if (isChangeRangesCacheable(value)) {
      setCacheEntry(changeRangesCache, cacheKey, value, CHANGE_RANGES_TTL_SECONDS);
      return value;
    }
  } catch (err) {
    console.warn(`[marketWsJs] change-ranges Python failed for ${sym}: ${err && err.message}`);
  }

  return null;
}

function sendJson(ws, msg) {
  try { ws.send(JSON.stringify(msg)); }
  catch (err) { console.warn('[marketWsJs] send failed:', err && err.message); }
}

async function streamBatch(ws, requestId, symbols, startedType, partialType, completeType, fetcher) {
  if (!symbols || !Array.isArray(symbols) || symbols.length === 0) {
    sendJson(ws, { type: 'error', request_id: requestId, message: 'symbols must be a non-empty list' });
    return;
  }
  sendJson(ws, { type: startedType, request_id: requestId, symbols });

  const tasks = symbols.map((sym) =>
    fetcher(sym)
      .then((value) => ({ sym, value }))
      .catch((err) => {
        console.warn(`[marketWsJs] unhandled error for ${sym}: ${err && err.message}`);
        return { sym, value: null };
      })
      .then(({ sym: doneSym, value }) => {
        const partial = { type: partialType, request_id: requestId, symbol: doneSym };
        if (value == null) partial.data = null;
        else partial.data = value;
        sendJson(ws, partial);
      })
  );

  await Promise.all(tasks);

  sendJson(ws, { type: completeType, request_id: requestId });
}

async function handleMarketWsMessage(ws, raw) {
  let msg;
  try { msg = JSON.parse(raw); } catch { return; }
  const action = msg.action;
  const requestId = Number(msg.request_id || 0) | 0;
  const symbols = Array.isArray(msg.symbols) ? msg.symbols : [];
  if (action === 'get_change_ranges') {
    await streamBatch(ws, requestId, symbols, 'change_ranges_started', 'change_ranges_partial', 'change_ranges_complete', (s) => fetchChangeRanges(s));
  } else if (action === 'get_symbol_data') {
    await streamBatch(ws, requestId, symbols, 'symbol_data_started', 'symbol_data_partial', 'symbol_data_complete', (s) => fetchSymbolData(s));
  } else if (action === 'ping') {
    sendJson(ws, { type: 'pong', request_id: requestId });
  } else if (action !== undefined) {
    sendJson(ws, { type: 'error', request_id: requestId, message: `Unknown action: ${action}` });
  }
}

/**
 * Handle a new WebSocket connection. The `ws` parameter is a
 * `ws` library WebSocket instance (already upgraded by the server).
 */
function handleMarketWsConnection(ws) {
  sendJson(ws, { type: 'connected' });
  ws.on('message', (data) => {
    handleMarketWsMessage(ws, data.toString());
  });
  ws.on('error', () => {});
  ws.on('close', () => {});
}

module.exports = { handleMarketWsConnection, handleMarketWsMessage };
