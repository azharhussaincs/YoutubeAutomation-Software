import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { vi } from 'vitest';

export function wrap(ui: ReactNode, route = '/') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
    </QueryClientProvider>
  );
}

type Handler = (url: string, init?: RequestInit) => unknown;

/** Route fetch calls to handlers keyed by "METHOD path-prefix". Records every call. */
export function mockFetch(routes: Record<string, Handler | unknown>) {
  const calls: { method: string; url: string; body: unknown }[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? 'GET').toUpperCase();
    let body: unknown = init?.body;
    if (typeof body === 'string') body = JSON.parse(body);
    calls.push({ method, url, body });
    const key = Object.keys(routes)
      .filter((k) => { const [m, p] = k.split(' '); return m === method && url.startsWith(p); })
      .sort((a, b) => b.length - a.length)[0];
    if (!key) return new Response(JSON.stringify({ detail: `unmocked ${method} ${url}` }), { status: 404 });
    const h = routes[key];
    const data = typeof h === 'function' ? (h as Handler)(url, init) : h;
    return new Response(data === undefined ? null : JSON.stringify(data), { status: data === undefined ? 204 : 200 });
  });
  vi.stubGlobal('fetch', fn);
  return calls;
}
