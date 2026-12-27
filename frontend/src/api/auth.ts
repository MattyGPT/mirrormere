import { ApiError, CSRF_HEADER, getCsrfToken, setCsrfToken } from './client';

export interface AuthUserSummary {
  id: number;
  username: string;
  display_name: string;
  role: 'admin' | 'member' | string;
  totp_enabled: boolean;
  passkey_count: number;
  created_at?: string;
}

export interface AuthStatusResponse {
  is_remote: boolean;
  read_only: boolean;
  setup_required: boolean;
  authenticated: boolean;
  mfa_pending: boolean;
  passkeys_available: boolean;
  user: AuthUserSummary | null;
  auth_method: string | null;
  csrf_token: string;
  public_origin: string;
}

export interface PasskeyItem {
  id: number;
  label: string;
  credential_id: string;
  created_at: string;
  last_used_at: string | null;
}

export interface DeviceTokenItem {
  id: number;
  name: string;
  token_prefix: string;
  scopes: string;
  created_at: string;
  last_used_at: string | null;
  last_ip: string | null;
  revoked: boolean;
}

export interface CreatedDeviceToken {
  id: number;
  name: string;
  token_prefix: string;
  token: string;
  scopes: string;
  created_at: string;
}

export interface TotpEnrollStartResponse {
  secret: string;
  otpauth_uri: string;
  qr_svg_data_uri: string;
}

async function authRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? 'GET').toUpperCase();
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...(init?.headers ? (init.headers as Record<string, string>) : {}),
  };
  if (init?.body && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  if (method !== 'GET' && method !== 'HEAD') {
    const csrf = getCsrfToken();
    if (csrf) {
      headers[CSRF_HEADER] = csrf;
    }
  }
  const resp = await fetch(path, {
    ...init,
    method,
    headers,
    credentials: 'same-origin',
  });
  let payload: unknown = null;
  try {
    payload = await resp.json();
  } catch {
    payload = null;
  }
  if (!resp.ok) {
    const msg =
      typeof payload === 'object' && payload !== null && 'detail' in payload
        ? String((payload as { detail: unknown }).detail)
        : `Auth request failed (${resp.status})`;
    throw new ApiError(resp.status, msg, payload);
  }
  return payload as T;
}

export async function getAuthStatus(): Promise<AuthStatusResponse> {
  const data = await authRequest<AuthStatusResponse>('/api/auth/status');
  if (data.csrf_token) {
    setCsrfToken(data.csrf_token);
  }
  return data;
}

export async function setupAdminAccount(payload: {
  username: string;
  display_name: string;
  password: string;
}): Promise<{ user: AuthUserSummary; authenticated: boolean }> {
  return authRequest('/api/auth/setup', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function loginWithPassword(payload: {
  username: string;
  password: string;
}): Promise<{ authenticated: boolean; mfa_required: boolean; user?: AuthUserSummary }> {
  return authRequest('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function verifyMfaCode(
  code: string,
): Promise<{ authenticated: boolean; user: AuthUserSummary | null }> {
  return authRequest('/api/auth/mfa/verify', {
    method: 'POST',
    body: JSON.stringify({ code }),
  });
}

export async function logoutSession(): Promise<void> {
  await authRequest('/api/auth/logout', { method: 'POST' });
}

export async function startTotpEnroll(): Promise<TotpEnrollStartResponse> {
  return authRequest('/api/auth/mfa/enroll/start', { method: 'POST' });
}

export async function confirmTotpEnroll(
  code: string,
): Promise<{ totp_enabled: boolean; recovery_codes: string[] }> {
  return authRequest('/api/auth/mfa/enroll/confirm', {
    method: 'POST',
    body: JSON.stringify({ code }),
  });
}

export async function disableTotpMfa(payload: {
  password?: string;
  code?: string;
}): Promise<{ totp_enabled: boolean }> {
  return authRequest('/api/auth/mfa/disable', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function listPasskeys(): Promise<PasskeyItem[]> {
  const res = await authRequest<{ items: PasskeyItem[] }>('/api/auth/passkeys');
  return res.items;
}

export async function deletePasskey(id: number): Promise<void> {
  await authRequest(`/api/auth/passkeys/${id}`, { method: 'DELETE' });
}

export async function listDeviceTokens(): Promise<DeviceTokenItem[]> {
  const res = await authRequest<{ items: DeviceTokenItem[] }>('/api/auth/tokens');
  return res.items;
}

export async function createDeviceToken(payload: {
  name: string;
  scopes?: 'full' | 'read';
}): Promise<CreatedDeviceToken> {
  return authRequest('/api/auth/tokens', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function revokeDeviceToken(id: number): Promise<void> {
  await authRequest(`/api/auth/tokens/${id}`, { method: 'DELETE' });
}

export async function listAuthUsers(): Promise<AuthUserSummary[]> {
  const res = await authRequest<{ items: AuthUserSummary[] }>('/api/auth/users');
  return res.items;
}

export async function createAuthUser(payload: {
  username: string;
  display_name: string;
  password: string;
  role: 'admin' | 'member';
}): Promise<{ user: AuthUserSummary }> {
  return authRequest('/api/auth/users', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function deleteAuthUser(id: number): Promise<void> {
  await authRequest(`/api/auth/users/${id}`, { method: 'DELETE' });
}

// ---------------------------------------------------------------------------
// Native Browser WebAuthn / Passkey Helpers (Zero External Dependencies)
// ---------------------------------------------------------------------------

function base64urlToBuffer(input: string): ArrayBuffer {
  const padded = input.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (input.length % 4)) % 4);
  const bin = atob(padded);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) {
    bytes[i] = bin.charCodeAt(i);
  }
  return bytes.buffer;
}

function bufferToBase64url(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 1) {
    bin += String.fromCharCode(bytes[i]!);
  }
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function isWebAuthnSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.PublicKeyCredential !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    typeof navigator.credentials?.create === 'function'
  );
}

export async function registerBrowserPasskey(label: string): Promise<PasskeyItem> {
  if (!isWebAuthnSupported()) {
    throw new Error('Passkeys are not supported in this browser or context (HTTPS or localhost required).');
  }
  const { challenge_id, options } = await authRequest<{
    challenge_id: string;
    options: Record<string, unknown>;
  }>('/api/auth/passkey/register/options', { method: 'POST' });

  const userObj = options.user as { id: string; name: string; displayName: string };
  const exclude = Array.isArray(options.excludeCredentials)
    ? (options.excludeCredentials as Array<{ id: string; type: PublicKeyCredentialType }>).map(
        (c) => ({ ...c, id: base64urlToBuffer(c.id) }),
      )
    : [];

  const publicKey: PublicKeyCredentialCreationOptions = {
    ...(options as unknown as PublicKeyCredentialCreationOptions),
    challenge: base64urlToBuffer(String(options.challenge)),
    user: {
      ...userObj,
      id: base64urlToBuffer(userObj.id),
    },
    excludeCredentials: exclude,
  };

  const cred = (await navigator.credentials.create({ publicKey })) as PublicKeyCredential | null;
  if (!cred) {
    throw new Error('Passkey creation was cancelled.');
  }
  const resp = cred.response as AuthenticatorAttestationResponse;
  const serialized = {
    id: cred.id,
    rawId: bufferToBase64url(cred.rawId),
    type: cred.type,
    response: {
      clientDataJSON: bufferToBase64url(resp.clientDataJSON),
      attestationObject: bufferToBase64url(resp.attestationObject),
      transports: typeof resp.getTransports === 'function' ? resp.getTransports() : [],
    },
  };

  const verified = await authRequest<{ passkey: PasskeyItem }>('/api/auth/passkey/register/verify', {
    method: 'POST',
    body: JSON.stringify({ challenge_id, credential: serialized, label }),
  });
  return verified.passkey;
}

export async function loginWithBrowserPasskey(
  username?: string,
): Promise<{ authenticated: boolean; user: AuthUserSummary }> {
  if (!isWebAuthnSupported()) {
    throw new Error('Passkeys are not supported in this browser.');
  }
  const { challenge_id, options } = await authRequest<{
    challenge_id: string;
    options: Record<string, unknown>;
  }>('/api/auth/passkey/login/options', {
    method: 'POST',
    body: JSON.stringify({ username: username?.trim() || null }),
  });

  const allow = Array.isArray(options.allowCredentials)
    ? (options.allowCredentials as Array<{ id: string; type: PublicKeyCredentialType }>).map(
        (c) => ({ ...c, id: base64urlToBuffer(c.id) }),
      )
    : undefined;

  const publicKey: PublicKeyCredentialRequestOptions = {
    ...(options as unknown as PublicKeyCredentialRequestOptions),
    challenge: base64urlToBuffer(String(options.challenge)),
    ...(allow ? { allowCredentials: allow } : {}),
  };

  const cred = (await navigator.credentials.get({ publicKey })) as PublicKeyCredential | null;
  if (!cred) {
    throw new Error('Passkey sign-in was cancelled.');
  }
  const resp = cred.response as AuthenticatorAssertionResponse;
  const serialized = {
    id: cred.id,
    rawId: bufferToBase64url(cred.rawId),
    type: cred.type,
    response: {
      clientDataJSON: bufferToBase64url(resp.clientDataJSON),
      authenticatorData: bufferToBase64url(resp.authenticatorData),
      signature: bufferToBase64url(resp.signature),
      userHandle: resp.userHandle ? bufferToBase64url(resp.userHandle) : null,
    },
  };

  return authRequest('/api/auth/passkey/login/verify', {
    method: 'POST',
    body: JSON.stringify({ challenge_id, credential: serialized }),
  });
}
