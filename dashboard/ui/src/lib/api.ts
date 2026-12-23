// Every write is a JSON POST with the X-Slipway-Action header; the launch-token cookie does the rest.
import type { DiffResponse, PolicyStatus } from '@/types';

export type JsonResult<T> = { notModified: true; json?: undefined; etag?: undefined } | { notModified?: false; json: T; etag: string | null };

export async function getJson<T = unknown>(url: string, etag?: string | null): Promise<JsonResult<T>> {
  const r = await fetch(url, { headers: etag ? { 'If-None-Match': etag } : {} });
  if (r.status === 304) return { notModified: true };
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((j as { error?: string; detail?: string }).error || (j as { detail?: string }).detail || `${r.status}`);
  return { json: j as T, etag: r.headers.get('ETag') };
}

// a fresh read that must have a body (no ETag)
export async function fetchJson<T = unknown>(url: string): Promise<T> {
  const r = await getJson<T>(url);
  if (r.notModified) throw new Error('no data');
  return r.json;
}

export async function fetchDiff(
  key: string,
  repo: string,
  mode: 'branch' | 'uncommitted' = 'branch',
  explain = false,
): Promise<DiffResponse> {
  const params = new URLSearchParams({ key, repo, mode });
  if (explain) params.set('explain', '1');
  return fetchJson<DiffResponse>(`/api/diff?${params.toString()}`);
}

export async function fetchPolicy(): Promise<PolicyStatus> {
  return fetchJson<PolicyStatus>('/api/policy');
}

export async function act<T = Record<string, unknown>>(url: string, action: string, body: unknown): Promise<T> {
  const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Slipway-Action': action }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((j as { error?: string; detail?: string }).error || (j as { detail?: string }).detail || `${r.status}`);
  return j as T;
}

export async function uploadImage(key: string, file: File): Promise<string> {
  const r = await fetch(`/api/attach?${new URLSearchParams({ key })}`, { method: 'POST', headers: { 'Content-Type': file.type, 'X-Slipway-Action': 'attach' }, body: file });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((j as { error?: string; detail?: string }).error || (j as { detail?: string }).detail || `${r.status}`);
  return (j as { id: string }).id;
}
