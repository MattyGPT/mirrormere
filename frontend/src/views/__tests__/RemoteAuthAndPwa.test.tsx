import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as authApi from '../../api/auth';
import { AuthGate } from '../../components/AuthGate';
import { LeftNavRail } from '../../components/LeftNavRail';
import { SecuritySettingsPanel } from '../../components/SecuritySettingsPanel';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Remote AuthGate, SecuritySettingsPanel & Mobile PWA Nav', () => {
  it('AuthGate handles password login -> MFA 2FA step -> authenticated callback', async () => {
    const loginSpy = vi.spyOn(authApi, 'loginWithPassword').mockResolvedValue({
      authenticated: false,
      mfa_required: true,
    });
    const mfaSpy = vi.spyOn(authApi, 'verifyMfaCode').mockResolvedValue({
      authenticated: true,
      user: {
        id: 1,
        username: 'matt',
        display_name: 'Matt',
        role: 'admin',
        totp_enabled: true,
        passkey_count: 1,
      },
    });
    const onAuthenticated = vi.fn();

    render(
      <AuthGate
        status={{
          is_remote: true,
          read_only: false,
          setup_required: false,
          authenticated: false,
          mfa_pending: false,
          passkeys_available: true,
          user: null,
          auth_method: null,
          csrf_token: 'csrf123',
          public_origin: 'https://mirrormere.app',
        }}
        onAuthenticated={onAuthenticated}
      />,
    );

    expect(screen.getByTestId('auth-gate-about-link')).toHaveAttribute('href', '/about');
    expect(screen.getByTestId('auth-gate-github-link')).toHaveAttribute(
      'href',
      'https://github.com/MattyGPT/mirrormere',
    );

    fireEvent.change(screen.getByTestId('auth-login-username'), { target: { value: 'matt' } });
    fireEvent.change(screen.getByTestId('auth-login-password'), {
      target: { value: 'correct-horse-battery-staple' },
    });
    fireEvent.click(screen.getByTestId('auth-login-submit'));

    await waitFor(() => expect(loginSpy).toHaveBeenCalled());
    const mfaInput = await screen.findByTestId('auth-mfa-input');
    fireEvent.change(mfaInput, { target: { value: '123456' } });
    fireEvent.click(screen.getByTestId('auth-mfa-submit'));

    await waitFor(() => expect(mfaSpy).toHaveBeenCalledWith('123456'));
    expect(onAuthenticated).toHaveBeenCalledTimes(1);
  });

  it('SecuritySettingsPanel enrolls TOTP MFA and creates a revocable device API token', async () => {
    vi.spyOn(authApi, 'getAuthStatus').mockResolvedValue({
      is_remote: false,
      read_only: false,
      setup_required: false,
      authenticated: true,
      mfa_pending: false,
      passkeys_available: false,
      user: {
        id: 1,
        username: 'matt',
        display_name: 'Matt',
        role: 'admin',
        totp_enabled: false,
        passkey_count: 0,
      },
      auth_method: 'local',
      csrf_token: 'csrf123',
      public_origin: 'https://mirrormere.app',
    });
    vi.spyOn(authApi, 'listPasskeys').mockResolvedValue([]);
    vi.spyOn(authApi, 'listDeviceTokens').mockResolvedValue([]);
    vi.spyOn(authApi, 'listAuthUsers').mockResolvedValue([]);
    vi.spyOn(authApi, 'startTotpEnroll').mockResolvedValue({
      secret: 'JBSWY3DPEHPK3PXP',
      otpauth_uri: 'otpauth://totp/Mirrormere:matt?secret=JBSWY3DPEHPK3PXP',
      qr_svg_data_uri: 'data:image/svg+xml;base64,PHN2Zy8+',
    });
    vi.spyOn(authApi, 'confirmTotpEnroll').mockResolvedValue({
      totp_enabled: true,
      recovery_codes: ['AAAA-1111', 'BBBB-2222'],
    });
    vi.spyOn(authApi, 'createDeviceToken').mockResolvedValue({
      id: 9,
      name: 'OPPO Find X9 Ultra',
      token_prefix: 'mmt_abcdef12',
      token: 'mmt_abcdef1234567890_secret',
      scopes: 'full',
      created_at: '2026-12-26T20:00:00Z',
    });

    render(<SecuritySettingsPanel />);

    const startBtn = await screen.findByTestId('start-totp-btn');
    fireEvent.click(startBtn);
    const codeInput = await screen.findByTestId('totp-confirm-input');
    fireEvent.change(codeInput, { target: { value: '654321' } });
    fireEvent.click(screen.getByTestId('totp-confirm-btn'));

    expect(await screen.findByText('AAAA-1111')).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText(/Device name/i), {
      target: { value: 'OPPO Find X9 Ultra' },
    });
    fireEvent.click(screen.getByTestId('create-device-token-btn'));
    expect(await screen.findByText('mmt_abcdef1234567890_secret')).toBeInTheDocument();
  });

  it('LeftNavRail exposes mobile primary tabs (Timeline, Map, Inbox, People) and More overflow sheet', () => {
    const onSelectView = vi.fn();
    const onUpload = vi.fn();
    render(
      <LeftNavRail
        activeView="timeline"
        onSelectView={onSelectView}
        onOpenCommandSearch={vi.fn()}
        onOpenAsk={vi.fn()}
        onOpenPipeline={vi.fn()}
        onOpenHelp={vi.fn()}
        onOpenSettings={vi.fn()}
        isRemote={true}
        onLogout={vi.fn()}
        onTriggerMobileUpload={onUpload}
      />,
    );

    expect(screen.getByTestId('mobile-nav-timeline')).toBeInTheDocument();
    expect(screen.getByTestId('mobile-nav-map')).toBeInTheDocument();
    expect(screen.getByTestId('mobile-nav-inbox')).toBeInTheDocument();
    expect(screen.getByTestId('mobile-nav-people')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('mobile-nav-more'));
    expect(screen.getByTestId('mobile-more-sheet')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('mobile-upload-btn'));
    expect(onUpload).toHaveBeenCalledTimes(1);
  });
});
