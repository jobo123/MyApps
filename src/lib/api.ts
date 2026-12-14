import { getAccessToken } from './firebaseAuth';
import type { TriageStatusResponse } from '../types/triage';

async function requestJson<T>(
  url: string,
  options: RequestInit = {},
  includeAuth = false
): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (!headers.has('Content-Type') && options.body) {
    headers.set('Content-Type', 'application/json');
  }
  if (includeAuth) {
    const token = getAccessToken();
    if (!token) {
      throw new Error('Gmail sign-in is required for live mode.');
    }
    headers.set('Authorization', `Bearer ${token}`);
  }

  const res = await fetch(url, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data as T;
}

export function fetchTriageStatus(accountId?: string): Promise<TriageStatusResponse> {
  const qs = accountId ? `?accountId=${encodeURIComponent(accountId)}` : '';
  return requestJson<TriageStatusResponse>(`/api/triage/status${qs}`);
}

export function runIngest(params: {
  source: 'sandbox' | 'live';
  query?: string;
  maxMessages?: number;
  full?: boolean;
}) {
  return requestJson<Record<string, unknown>>(
    '/api/triage/ingest',
    {
      method: 'POST',
      body: JSON.stringify(params),
    },
    params.source === 'live'
  );
}

export function runClassify(params: { limit?: number; force?: boolean }) {
  return requestJson<Record<string, unknown>>('/api/triage/classify', {
    method: 'POST',
    body: JSON.stringify(params),
  });
}

export function runAct(params: {
  mode: 'dry_run' | 'live';
  source: 'sandbox' | 'live';
  limit?: number;
}) {
  return requestJson<Record<string, unknown>>(
    '/api/triage/act',
    {
      method: 'POST',
      body: JSON.stringify(params),
    },
    params.mode === 'live' && params.source === 'live'
  );
}

export function runEvaluate(params: { source: 'sandbox' | 'live' }) {
  return requestJson<Record<string, unknown>>(
    '/api/triage/evaluate',
    {
      method: 'POST',
      body: JSON.stringify(params),
    },
    params.source === 'live'
  );
}

export function submitManualOverride(params: {
  messageId: string;
  labels: string[];
  source: 'sandbox' | 'live';
}) {
  return requestJson<Record<string, unknown>>(
    '/api/triage/override',
    {
      method: 'POST',
      body: JSON.stringify(params),
    },
    params.source === 'live'
  );
}

export function resetAccountState(accountId: string) {
  return requestJson<Record<string, unknown>>('/api/triage/reset', {
    method: 'POST',
    body: JSON.stringify({ accountId }),
  });
}
