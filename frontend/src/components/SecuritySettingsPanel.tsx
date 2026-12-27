import { useCallback, useEffect, useState } from 'react';
import {
  Check,
  Copy,
  Fingerprint,
  KeyRound,
  Loader2,
  Plus,
  ShieldAlert,
  ShieldCheck,
  Smartphone,
  Trash2,
  UserPlus,
  Users,
} from 'lucide-react';
import {
  type AuthStatusResponse,
  type AuthUserSummary,
  type CreatedDeviceToken,
  type DeviceTokenItem,
  type PasskeyItem,
  type TotpEnrollStartResponse,
  confirmTotpEnroll,
  createAuthUser,
  createDeviceToken,
  deleteAuthUser,
  deletePasskey,
  disableTotpMfa,
  getAuthStatus,
  isWebAuthnSupported,
  listAuthUsers,
  listDeviceTokens,
  listPasskeys,
  registerBrowserPasskey,
  revokeDeviceToken,
  setupAdminAccount,
  startTotpEnroll,
} from '../api/auth';

export function SecuritySettingsPanel() {
  const [status, setStatus] = useState<AuthStatusResponse | null>(null);
  const [passkeys, setPasskeys] = useState<PasskeyItem[]>([]);
  const [tokens, setTokens] = useState<DeviceTokenItem[]>([]);
  const [users, setUsers] = useState<AuthUserSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);

  // Initial setup form (when running locally before remote account exists)
  const [setupUser, setSetupUser] = useState('matt');
  const [setupDisplay, setSetupDisplay] = useState('Matt');
  const [setupPass, setSetupPass] = useState('');

  // Passkey enrollment
  const [passkeyLabel, setPasskeyLabel] = useState('');
  const [busyPasskey, setBusyPasskey] = useState(false);

  // TOTP enrollment
  const [totpEnroll, setTotpEnroll] = useState<TotpEnrollStartResponse | null>(null);
  const [totpVerifyCode, setTotpVerifyCode] = useState('');
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);
  const [disableMfaInput, setDisableMfaInput] = useState('');

  // Device token creation
  const [newTokenName, setNewTokenName] = useState('');
  const [newTokenScope, setNewTokenScope] = useState<'full' | 'read'>('full');
  const [createdToken, setCreatedToken] = useState<CreatedDeviceToken | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // Add family user
  const [newUsername, setNewUsername] = useState('');
  const [newDisplay, setNewDisplay] = useState('');
  const [newUserPass, setNewUserPass] = useState('');
  const [newUserRole, setNewUserRole] = useState<'member' | 'admin'>('member');

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const st = await getAuthStatus();
      setStatus(st);
      if (st.user) {
        const [pks, toks] = await Promise.all([listPasskeys(), listDeviceTokens()]);
        setPasskeys(pks);
        setTokens(toks);
        if (st.user.role === 'admin') {
          setUsers(await listAuthUsers());
        }
      }
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const copyText = (text: string, id: string) => {
    void navigator.clipboard?.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId((prev) => (prev === id ? null : prev)), 2000);
  };

  const handleInitialSetup = async (e: React.FormEvent) => {
    e.preventDefault();
    setNotice(null);
    try {
      await setupAdminAccount({
        username: setupUser.trim(),
        display_name: setupDisplay.trim() || setupUser.trim(),
        password: setupPass,
      });
      setSetupPass('');
      setNotice({ tone: 'ok', text: 'Admin account created. Now enroll a Passkey and/or Authenticator MFA below!' });
      await refresh();
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleAddPasskey = async () => {
    setNotice(null);
    setBusyPasskey(true);
    try {
      const label = passkeyLabel.trim() || 'My Device Passkey';
      await registerBrowserPasskey(label);
      setPasskeyLabel('');
      setNotice({ tone: 'ok', text: `Passkey "${label}" enrolled!` });
      await refresh();
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusyPasskey(false);
    }
  };

  const handleDeletePasskey = async (id: number) => {
    setNotice(null);
    try {
      await deletePasskey(id);
      setPasskeys((prev) => prev.filter((p) => p.id !== id));
      setNotice({ tone: 'ok', text: 'Passkey removed.' });
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleStartTotp = async () => {
    setNotice(null);
    setRecoveryCodes(null);
    try {
      const res = await startTotpEnroll();
      setTotpEnroll(res);
      setTotpVerifyCode('');
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleConfirmTotp = async (e: React.FormEvent) => {
    e.preventDefault();
    setNotice(null);
    try {
      const res = await confirmTotpEnroll(totpVerifyCode);
      setTotpEnroll(null);
      setTotpVerifyCode('');
      setRecoveryCodes(res.recovery_codes);
      setNotice({ tone: 'ok', text: 'Authenticator MFA enabled! Save your 8 recovery codes below.' });
      await refresh();
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleDisableTotp = async () => {
    setNotice(null);
    try {
      const val = disableMfaInput.trim();
      const isCode = /^\d{6}$/.test(val);
      await disableTotpMfa(isCode ? { code: val } : { password: val });
      setDisableMfaInput('');
      setNotice({ tone: 'ok', text: 'Authenticator MFA disabled.' });
      await refresh();
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleCreateToken = async (e: React.FormEvent) => {
    e.preventDefault();
    setNotice(null);
    try {
      const tok = await createDeviceToken({ name: newTokenName.trim(), scopes: newTokenScope });
      setCreatedToken(tok);
      setNewTokenName('');
      await refresh();
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleRevokeToken = async (id: number) => {
    setNotice(null);
    try {
      await revokeDeviceToken(id);
      setNotice({ tone: 'ok', text: 'Device token revoked.' });
      await refresh();
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setNotice(null);
    try {
      await createAuthUser({
        username: newUsername.trim(),
        display_name: newDisplay.trim() || newUsername.trim(),
        password: newUserPass,
        role: newUserRole,
      });
      setNewUsername('');
      setNewDisplay('');
      setNewUserPass('');
      setNotice({ tone: 'ok', text: 'Account created! They can now sign in on mirrormere.app and enroll their own Passkey & MFA.' });
      await refresh();
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  const handleDeleteUser = async (id: number) => {
    setNotice(null);
    try {
      await deleteAuthUser(id);
      setNotice({ tone: 'ok', text: 'Account removed.' });
      await refresh();
    } catch (err) {
      setNotice({ tone: 'err', text: err instanceof Error ? err.message : String(err) });
    }
  };

  if (loading && !status) {
    return (
      <div className="py-10 flex items-center justify-center gap-2 text-xs text-[var(--mm-fg-muted)]">
        <Loader2 className="w-4 h-4 animate-spin" />
        <span>Loading security settings…</span>
      </div>
    );
  }

  return (
    <div className="space-y-5 text-xs" data-testid="security-settings-panel">
      {notice && (
        <div
          className={`px-3 py-2 border mm-radius ${
            notice.tone === 'ok'
              ? 'bg-[var(--mm-success)]/10 border-[var(--mm-success)]/40 text-[var(--mm-success)]'
              : 'bg-[var(--mm-danger)]/10 border-[var(--mm-danger)]/40 text-[var(--mm-danger)]'
          }`}
        >
          {notice.text}
        </div>
      )}

      {/* Connection Status Banner */}
      <div className="p-3.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <div className="font-semibold text-[var(--mm-fg)] flex items-center gap-1.5">
            <ShieldCheck className="w-4 h-4 text-[var(--mm-accent)]" />
            <span>Remote Access &amp; Mobile Security</span>
          </div>
          <div className="text-[11px] text-[var(--mm-fg-muted)]">
            Local desktop (<span className="font-mono-tabular">127.0.0.1</span>) stays seamless; remote traffic (<span className="font-mono-tabular">mirrormere.app</span>) strictly enforces Passkey/MFA login or per-device Bearer tokens.
          </div>
        </div>
        {status?.user && (
          <span className="px-2 py-1 text-[11px] font-mono-tabular border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] mm-radius">
            {status.user.display_name} ({status.user.role})
          </span>
        )}
      </div>

      {/* Initial Account Setup (if not yet initialized) */}
      {status?.setup_required && (
        <form
          onSubmit={handleInitialSetup}
          className="p-4 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/5 mm-radius space-y-3"
        >
          <div className="font-semibold text-sm flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 text-[var(--mm-accent)]" />
            <span>Step 1: Create Your Admin Account</span>
          </div>
          <p className="text-[11px] text-[var(--mm-fg-muted)]">
            Set up your primary account before signing in from <span className="font-mono-tabular">mirrormere.app</span>. You can then enroll Passkeys, Authenticator MFA, Emily&apos;s account, and Android API tokens.
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
            <input
              type="text"
              required
              value={setupUser}
              onChange={(e) => setSetupUser(e.target.value)}
              placeholder="Username (e.g. matt)"
              className="px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            />
            <input
              type="text"
              value={setupDisplay}
              onChange={(e) => setSetupDisplay(e.target.value)}
              placeholder="Display Name"
              className="px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            />
            <input
              type="password"
              required
              minLength={10}
              value={setupPass}
              onChange={(e) => setSetupPass(e.target.value)}
              placeholder="Password (10+ chars)"
              className="px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            />
          </div>
          <button
            type="submit"
            className="px-3.5 py-1.5 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
          >
            Create Admin Account
          </button>
        </form>
      )}

      {status?.user && (
        <>
          {/* Section 1: Passkeys (WebAuthn / FIDO2) */}
          <section className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/40 mm-radius space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="font-semibold text-sm flex items-center gap-2">
                <Fingerprint className="w-4 h-4 text-[var(--mm-accent)]" />
                <span>Passkeys (WebAuthn / Biometrics)</span>
              </div>
              <span className="text-[11px] text-[var(--mm-fg-muted)]">
                {passkeys.length} enrolled
              </span>
            </div>
            <p className="text-[11px] text-[var(--mm-fg-muted)]">
              Enroll your phone fingerprint/face unlock, 1Password, Bitwarden, or Vivaldi passkey for phishing-resistant 1-tap sign-in on <span className="font-mono-tabular">mirrormere.app</span>.
              Enroll passkeys while visiting <span className="font-mono-tabular">https://mirrormere.app</span> so they bind to your domain.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                value={passkeyLabel}
                onChange={(e) => setPasskeyLabel(e.target.value)}
                placeholder="Device label (e.g. OPPO Find X9 Ultra, ProArt Vivaldi)"
                className="flex-1 min-w-[200px] px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              />
              <button
                type="button"
                disabled={busyPasskey || !isWebAuthnSupported()}
                onClick={() => void handleAddPasskey()}
                data-testid="enroll-passkey-btn"
                className="inline-flex items-center gap-1.5 px-3 py-1.5 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
              >
                {busyPasskey ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                <span>Enroll Passkey</span>
              </button>
            </div>
            {passkeys.length > 0 && (
              <div className="divide-y divide-[var(--mm-border)]/60 border border-[var(--mm-border)]/70 mm-radius">
                {passkeys.map((pk) => (
                  <div key={pk.id} className="px-3 py-2 flex items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-medium truncate">{pk.label}</div>
                      <div className="text-[10px] text-[var(--mm-fg-muted)] font-mono-tabular">
                        Added {pk.created_at.slice(0, 10)}
                        {pk.last_used_at ? ` · Last used ${pk.last_used_at.slice(0, 10)}` : ''}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => void handleDeletePasskey(pk.id)}
                      className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                      title="Remove passkey"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Section 2: TOTP Authenticator MFA */}
          <section className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/40 mm-radius space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="font-semibold text-sm flex items-center gap-2">
                <KeyRound className="w-4 h-4 text-[var(--mm-accent)]" />
                <span>Authenticator App MFA (TOTP)</span>
              </div>
              <span
                className={`px-2 py-0.5 text-[10px] font-semibold uppercase rounded-full ${
                  status.user.totp_enabled
                    ? 'bg-[var(--mm-success)]/15 text-[var(--mm-success)] border border-[var(--mm-success)]/40'
                    : 'bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] border border-[var(--mm-warning)]/40'
                }`}
              >
                {status.user.totp_enabled ? 'Enabled' : 'Not Enabled'}
              </span>
            </div>

            {!status.user.totp_enabled && !totpEnroll && (
              <button
                type="button"
                onClick={() => void handleStartTotp()}
                data-testid="start-totp-btn"
                className="px-3 py-1.5 font-semibold border border-[var(--mm-accent)]/60 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/10 mm-radius"
              >
                Set Up Authenticator App (QR Code)
              </button>
            )}

            {totpEnroll && (
              <form onSubmit={handleConfirmTotp} className="space-y-3 pt-1">
                <div className="flex flex-wrap items-start gap-4">
                  <img
                    src={totpEnroll.qr_svg_data_uri}
                    alt="Scan with Authenticator app"
                    className="w-36 h-36 bg-white p-1.5 rounded border border-[var(--mm-border)]"
                  />
                  <div className="flex-1 min-w-[200px] space-y-2">
                    <div className="text-[11px] text-[var(--mm-fg-muted)]">
                      Scan with 1Password, Bitwarden, Ente Auth, or Google Authenticator, or paste this setup key:
                    </div>
                    <div className="flex items-center gap-1.5">
                      <code className="px-2 py-1 bg-[var(--mm-bg)] border border-[var(--mm-border)] font-mono-tabular text-[11px] mm-radius select-all">
                        {totpEnroll.secret}
                      </code>
                      <button
                        type="button"
                        onClick={() => copyText(totpEnroll.secret, 'totp-secret')}
                        className="p-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] mm-radius"
                      >
                        {copiedId === 'totp-secret' ? <Check className="w-3.5 h-3.5 text-[var(--mm-success)]" /> : <Copy className="w-3.5 h-3.5" />}
                      </button>
                    </div>
                    <div className="flex items-center gap-2 pt-1">
                      <input
                        type="text"
                        required
                        inputMode="numeric"
                        placeholder="6-digit code"
                        value={totpVerifyCode}
                        onChange={(e) => setTotpVerifyCode(e.target.value)}
                        data-testid="totp-confirm-input"
                        className="w-36 px-2.5 py-1.5 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                      />
                      <button
                        type="submit"
                        data-testid="totp-confirm-btn"
                        className="px-3 py-1.5 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
                      >
                        Confirm &amp; Enable
                      </button>
                    </div>
                  </div>
                </div>
              </form>
            )}

            {recoveryCodes && (
              <div className="p-3 border border-[var(--mm-warning)]/40 bg-[var(--mm-warning)]/10 mm-radius space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-[var(--mm-warning)]">
                    Save Your One-Time Recovery Codes (shown once)
                  </span>
                  <button
                    type="button"
                    onClick={() => copyText(recoveryCodes.join('\n'), 'recovery-codes')}
                    className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius"
                  >
                    {copiedId === 'recovery-codes' ? <Check className="w-3 h-3 text-[var(--mm-success)]" /> : <Copy className="w-3 h-3" />}
                    <span>Copy All</span>
                  </button>
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5 font-mono-tabular text-[11px]">
                  {recoveryCodes.map((c) => (
                    <div key={c} className="px-2 py-1 bg-[var(--mm-bg)] border border-[var(--mm-border)] text-center mm-radius">
                      {c}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {status.user.totp_enabled && (
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <input
                  type="password"
                  value={disableMfaInput}
                  onChange={(e) => setDisableMfaInput(e.target.value)}
                  placeholder="Enter password or 6-digit code to disable MFA"
                  className="flex-1 min-w-[200px] px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                />
                <button
                  type="button"
                  disabled={!disableMfaInput.trim()}
                  onClick={() => void handleDisableTotp()}
                  className="px-3 py-1.5 border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/10 disabled:opacity-40 mm-radius"
                >
                  Disable MFA
                </button>
              </div>
            )}
          </section>

          {/* Section 3: Per-Device API Tokens (Native Android App / CLI) */}
          <section className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/40 mm-radius space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="font-semibold text-sm flex items-center gap-2">
                <Smartphone className="w-4 h-4 text-[var(--mm-accent)]" />
                <span>Device API Tokens (Android App &amp; CLI)</span>
              </div>
              <span className="text-[11px] text-[var(--mm-fg-muted)]">
                {tokens.filter((t) => !t.revoked).length} active
              </span>
            </div>
            <p className="text-[11px] text-[var(--mm-fg-muted)]">
              Create a revocable <span className="font-mono-tabular">Bearer</span> token per phone or script. Stored strictly as a SHA-256 hash.
            </p>
            <form onSubmit={handleCreateToken} className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                required
                value={newTokenName}
                onChange={(e) => setNewTokenName(e.target.value)}
                placeholder="Device name (e.g. OPPO Find X9 Ultra Android)"
                className="flex-1 min-w-[180px] px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              />
              <select
                value={newTokenScope}
                onChange={(e) => setNewTokenScope(e.target.value as 'full' | 'read')}
                className="px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
              >
                <option value="full">Full Access</option>
                <option value="read">Read-Only</option>
              </select>
              <button
                type="submit"
                data-testid="create-device-token-btn"
                className="inline-flex items-center gap-1 px-3 py-1.5 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
              >
                <Plus className="w-3.5 h-3.5" />
                <span>Create Token</span>
              </button>
            </form>

            {createdToken && (
              <div className="p-3 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/10 mm-radius space-y-1.5">
                <div className="font-semibold text-[var(--mm-success)]">
                  Token created for &ldquo;{createdToken.name}&rdquo; — copy now (shown once):
                </div>
                <div className="flex items-center gap-2">
                  <code className="flex-1 px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] font-mono-tabular text-[11px] break-all mm-radius select-all">
                    {createdToken.token}
                  </code>
                  <button
                    type="button"
                    onClick={() => copyText(createdToken.token, 'created-token')}
                    className="px-2.5 py-1.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] mm-radius shrink-0"
                  >
                    {copiedId === 'created-token' ? <Check className="w-3.5 h-3.5 text-[var(--mm-success)]" /> : <Copy className="w-3.5 h-3.5" />}
                  </button>
                </div>
              </div>
            )}

            {tokens.length > 0 && (
              <div className="divide-y divide-[var(--mm-border)]/60 border border-[var(--mm-border)]/70 mm-radius">
                {tokens.map((t) => (
                  <div key={t.id} className="px-3 py-2 flex items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className={`font-medium truncate ${t.revoked ? 'line-through text-[var(--mm-fg-muted)]' : ''}`}>
                          {t.name}
                        </span>
                        <code className="text-[10px] text-[var(--mm-fg-muted)] font-mono-tabular">
                          {t.token_prefix}…
                        </code>
                        {t.revoked && (
                          <span className="text-[10px] text-[var(--mm-danger)] uppercase">Revoked</span>
                        )}
                      </div>
                      <div className="text-[10px] text-[var(--mm-fg-muted)] font-mono-tabular">
                        Created {t.created_at.slice(0, 10)}
                        {t.last_used_at ? ` · Last used ${t.last_used_at.slice(0, 10)}` : ' · Never used'}
                        {t.last_ip ? ` (${t.last_ip})` : ''}
                      </div>
                    </div>
                    {!t.revoked && (
                      <button
                        type="button"
                        onClick={() => void handleRevokeToken(t.id)}
                        className="px-2 py-1 text-[11px] border border-[var(--mm-danger)]/40 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/10 mm-radius shrink-0"
                      >
                        Revoke
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Section 4: Family Accounts (Admin only) */}
          {status.user.role === 'admin' && (
            <section className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/40 mm-radius space-y-3">
              <div className="font-semibold text-sm flex items-center gap-2">
                <Users className="w-4 h-4 text-[var(--mm-accent)]" />
                <span>Family Accounts</span>
              </div>
              <div className="divide-y divide-[var(--mm-border)]/60 border border-[var(--mm-border)]/70 mm-radius">
                {users.map((u) => (
                  <div key={u.id} className="px-3 py-2 flex items-center justify-between gap-2">
                    <div>
                      <div className="font-medium">
                        {u.display_name}{' '}
                        <span className="text-[var(--mm-fg-muted)] font-mono-tabular">@{u.username}</span>
                      </div>
                      <div className="text-[10px] text-[var(--mm-fg-muted)]">
                        {u.role} · {u.passkey_count} passkeys · MFA {u.totp_enabled ? 'on' : 'off'}
                      </div>
                    </div>
                    {u.id !== status.user?.id && (
                      <button
                        type="button"
                        onClick={() => void handleDeleteUser(u.id)}
                        className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                        title="Remove account"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>
                ))}
              </div>
              <form onSubmit={handleCreateUser} className="grid grid-cols-1 sm:grid-cols-4 gap-2 pt-1">
                <input
                  type="text"
                  required
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                  placeholder="Username (e.g. emily)"
                  className="px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                />
                <input
                  type="text"
                  value={newDisplay}
                  onChange={(e) => setNewDisplay(e.target.value)}
                  placeholder="Display Name"
                  className="px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                />
                <input
                  type="password"
                  required
                  minLength={10}
                  value={newUserPass}
                  onChange={(e) => setNewUserPass(e.target.value)}
                  placeholder="Initial password (10+)"
                  className="px-2.5 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                />
                <div className="flex items-center gap-1.5">
                  <select
                    value={newUserRole}
                    onChange={(e) => setNewUserRole(e.target.value as 'member' | 'admin')}
                    className="px-2 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  >
                    <option value="member">Member</option>
                    <option value="admin">Admin</option>
                  </select>
                  <button
                    type="submit"
                    className="flex-1 inline-flex items-center justify-center gap-1 px-2.5 py-1.5 font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
                  >
                    <UserPlus className="w-3.5 h-3.5" />
                    <span>Add</span>
                  </button>
                </div>
              </form>
            </section>
          )}
        </>
      )}
    </div>
  );
}
