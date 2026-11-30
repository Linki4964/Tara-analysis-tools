import type { ApiProfileInput } from '../api/taraApi';

export type ApiTestTarget = {
  provider?: string;
  model?: string;
  base_url?: string;
  api_key?: string;
  hasStoredKey?: boolean;
};

export type ProfileConnection = {
  fingerprint: string;
  state: 'testing' | 'success' | 'error';
  latencyMs?: number;
  message?: string;
};

export const profileTestId = (name?: string) => name === undefined ? 'environment' : `profile:${name}`;

export function targetFingerprint(target: ApiTestTarget): string {
  return JSON.stringify([target.provider, target.model, target.base_url, target.api_key, target.hasStoredKey]);
}

/** Format the already-masked value returned by the backend; never expose a raw key. */
export function compactKeyMask(mask?: string): string {
  if (!mask) return '';
  if (mask.length > 8 && /^.{4}\*+.{4}$/.test(mask)) {
    return `${mask.slice(0, 4)}...${mask.slice(-4)}`;
  }
  return '••••••••';
}

/** Use the existing server-side credential reference without sending a secret or mask. */
export function profileTestPayload(target: ApiTestTarget, name?: string): ApiProfileInput {
  const hasStoredKey = Boolean(target.hasStoredKey ?? target.api_key);
  return {
    provider: target.provider || 'auto',
    api_key: '',
    model: target.model || undefined,
    base_url: target.base_url || undefined,
    original_name: name,
    keep_key: hasStoredKey,
    use_env_key: name === undefined && hasStoredKey,
  };
}
