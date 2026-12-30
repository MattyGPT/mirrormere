import { useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  ExternalLink,
  Fingerprint,
  KeyRound,
  Loader2,
  Lock,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';
import {
  type AuthStatusResponse,
  isWebAuthnSupported,
  loginWithBrowserPasskey,
  loginWithPassword,
  setupAdminAccount,
  verifyMfaCode,
} from '../api/auth';

interface AuthGateProps {
  status: AuthStatusResponse;
  onAuthenticated: () => void;
}

export function AuthGate({ status, onAuthenticated }: AuthGateProps) {
  const [step, setStep] = useState<'setup' | 'login' | 'mfa'>(
    status.setup_required ? 'setup' : status.mfa_pending ? 'mfa' : 'login',
  );
  const [username, setUsername] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [mfaCode, setMfaCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canPasskey = isWebAuthnSupported() && status.passkeys_available;

  const handleSetupSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (password.length < 10) {
      setError('Use a strong password of at least 10 characters.');
      return;
    }
    if (password !== confirmPassword) {
      setError('Passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      await setupAdminAccount({
        username: username.trim(),
        display_name: displayName.trim() || username.trim(),
        password,
      });
      onAuthenticated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleLoginSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const res = await loginWithPassword({ username: username.trim(), password });
      if (res.mfa_required) {
        setStep('mfa');
        setMfaCode('');
      } else if (res.authenticated) {
        onAuthenticated();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleMfaSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await verifyMfaCode(mfaCode.trim());
      onAuthenticated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handlePasskeyLogin = async () => {
    setError(null);
    setBusy(true);
    try {
      await loginWithBrowserPasskey(username.trim() || undefined);
      onAuthenticated();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      data-testid="auth-gate"
      className="min-h-screen w-full bg-[var(--mm-bg)] text-[var(--mm-fg)] flex flex-col items-center justify-center p-4"
    >
      <div className="w-full max-w-sm border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden">
        <div className="px-6 pt-6 pb-4 border-b border-[var(--mm-border)]/70 flex flex-col items-center text-center gap-2">
          <div className="w-11 h-11 rounded-2xl bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/40 flex items-center justify-center text-[var(--mm-accent)]">
            <Sparkles className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-lg font-semibold tracking-tight">Mirrormere</h1>
            <p className="text-xs text-[var(--mm-fg-muted)] mt-0.5">
              {step === 'setup'
                ? 'Create your admin account to secure remote access'
                : step === 'mfa'
                  ? 'Two-factor verification required'
                  : 'Private photo library sign-in'}
            </p>
          </div>
          {status.read_only && (
            <div className="mt-1 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-amber-500/15 border border-amber-400/35 text-amber-300 text-[11px]">
              <Lock className="w-3 h-3" />
              <span>Standby Replica (Read-Only)</span>
            </div>
          )}
        </div>

        <div className="p-6 space-y-4">
          {error && (
            <div
              role="alert"
              data-testid="auth-error"
              className="flex items-start gap-2 px-3 py-2 text-xs bg-[var(--mm-danger)]/10 border border-[var(--mm-danger)]/40 text-[var(--mm-danger)] mm-radius"
            >
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {step === 'setup' && (
            <form onSubmit={handleSetupSubmit} className="space-y-3">
              <div>
                <label className="block text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)] mb-1">
                  Username
                </label>
                <input
                  type="text"
                  required
                  autoComplete="username"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="matt"
                  data-testid="auth-setup-username"
                  className="w-full px-3 py-2 text-sm bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)] mb-1">
                  Display Name
                </label>
                <input
                  type="text"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="Matt"
                  className="w-full px-3 py-2 text-sm bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)] mb-1">
                  Password (10+ characters)
                </label>
                <input
                  type="password"
                  required
                  minLength={10}
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  data-testid="auth-setup-password"
                  className="w-full px-3 py-2 text-sm bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </div>
              <div>
                <label className="block text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)] mb-1">
                  Confirm Password
                </label>
                <input
                  type="password"
                  required
                  minLength={10}
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  data-testid="auth-setup-confirm"
                  className="w-full px-3 py-2 text-sm bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </div>
              <button
                type="submit"
                disabled={busy}
                data-testid="auth-setup-submit"
                className="w-full py-2.5 px-4 text-sm font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius flex items-center justify-center gap-2"
              >
                {busy && <Loader2 className="w-4 h-4 animate-spin" />}
                <span>Create Admin Account</span>
              </button>
            </form>
          )}

          {step === 'login' && (
            <div className="space-y-4">
              {canPasskey && (
                <>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handlePasskeyLogin()}
                    data-testid="auth-passkey-btn"
                    className="w-full py-2.5 px-4 text-sm font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius flex items-center justify-center gap-2 shadow-lg"
                  >
                    {busy ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <Fingerprint className="w-4 h-4" />
                    )}
                    <span>Sign in with Passkey</span>
                  </button>
                  <div className="relative flex items-center justify-center">
                    <div className="border-t border-[var(--mm-border)] w-full" />
                    <span className="px-2.5 text-[11px] text-[var(--mm-fg-muted)] bg-[var(--mm-bg-elevated)] shrink-0">
                      or password
                    </span>
                    <div className="border-t border-[var(--mm-border)] w-full" />
                  </div>
                </>
              )}

              <form onSubmit={handleLoginSubmit} className="space-y-3">
                <div>
                  <label className="block text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)] mb-1">
                    Username
                  </label>
                  <input
                    type="text"
                    required
                    autoComplete="username webauthn"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="matt"
                    data-testid="auth-login-username"
                    className="w-full px-3 py-2 text-sm bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  />
                </div>
                <div>
                  <label className="block text-[11px] uppercase tracking-wider text-[var(--mm-fg-muted)] mb-1">
                    Password
                  </label>
                  <input
                    type="password"
                    required
                    autoComplete="current-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    data-testid="auth-login-password"
                    className="w-full px-3 py-2 text-sm bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                  />
                </div>
                <button
                  type="submit"
                  disabled={busy}
                  data-testid="auth-login-submit"
                  className={`w-full py-2.5 px-4 text-sm font-semibold disabled:opacity-50 mm-radius flex items-center justify-center gap-2 ${
                    canPasskey
                      ? 'border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)]'
                      : 'bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90'
                  }`}
                >
                  {busy ? (
                    <Loader2 className="w-4 h-4 animate-spin" />
                  ) : (
                    <KeyRound className="w-4 h-4" />
                  )}
                  <span>Continue</span>
                </button>
              </form>
            </div>
          )}

          {step === 'mfa' && (
            <form onSubmit={handleMfaSubmit} className="space-y-3">
              <div className="flex items-center gap-2 text-xs text-[var(--mm-fg-muted)]">
                <ShieldCheck className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
                <span>Enter the 6-digit code from your authenticator app or a recovery code.</span>
              </div>
              <input
                type="text"
                required
                autoFocus
                autoComplete="one-time-code"
                inputMode="text"
                value={mfaCode}
                onChange={(e) => setMfaCode(e.target.value)}
                placeholder="123456 or XXXX-XXXX"
                data-testid="auth-mfa-input"
                className="w-full px-3 py-2.5 text-center text-base font-mono-tabular tracking-widest bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              />
              <button
                type="submit"
                disabled={busy}
                data-testid="auth-mfa-submit"
                className="w-full py-2.5 px-4 text-sm font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius flex items-center justify-center gap-2"
              >
                {busy && <Loader2 className="w-4 h-4 animate-spin" />}
                <span>Verify &amp; Sign In</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setStep('login');
                  setError(null);
                }}
                className="w-full py-1.5 text-xs text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                ← Back to sign in
              </button>
            </form>
          )}
        </div>
      </div>

      {/* Prominent Public Homepage & Open-Source CTA */}
      <div className="mt-4 w-full max-w-sm border border-[var(--mm-accent)]/35 bg-[var(--mm-bg-elevated)]/90 shadow-xl mm-radius p-4 space-y-3">
        <div className="space-y-1">
          <div className="text-xs font-semibold text-[var(--mm-fg)] flex items-center gap-1.5">
            <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
            <span>What is Mirrormere?</span>
          </div>
          <p className="text-[11px] text-[var(--mm-fg-muted)] leading-relaxed">
            Open-source, local-first 6K photo library, OKLab darkroom, native Android app &amp;
            instant Cloudflare-cached shared galleries.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <a
            href="/about"
            data-testid="auth-gate-about-link"
            className="flex-1 inline-flex items-center justify-center gap-1.5 py-2 px-3 text-xs font-semibold bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/55 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)] hover:text-[#11121a] transition-colors mm-radius"
          >
            <span>Explore Mirrormere</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </a>
          <a
            href="https://github.com/MattyGPT/mirrormere"
            target="_blank"
            rel="noopener noreferrer"
            data-testid="auth-gate-github-link"
            className="inline-flex items-center justify-center gap-1.5 py-2 px-3 text-xs font-medium bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)]/50 transition-colors mm-radius"
          >
            <span>GitHub</span>
            <ExternalLink className="w-3 h-3" />
          </a>
        </div>
      </div>
    </div>
  );
}
