// Auth and session logic for App.svelte: what to do at start-up (stored token, OAuth and email-verification
// fragments), what the browser keeps between visits, and what /auth/me says about the signed-in account.
import { changePassword, fetchMe, verifyEmail } from '../api';

export type StartupOutcome =
  | { kind: 'none' }
  // fresh: just signed in through a fragment, so the caller stores the session; otherwise it came from storage
  | { kind: 'signed-in'; token: string; email: string; fresh: boolean }
  | { kind: 'notice'; message: string }
  // a confirmation link: the caller asks for a password, then calls confirmEmailAddress with this token
  | { kind: 'confirm-email'; token: string }
  | { kind: 'error'; message: string };

export interface AccountState {
  isAdmin: boolean;
  mustChangePassword: boolean;
  isPending: boolean;
}

// User-friendly error messages for OAuth errors
const oauthErrorMessages: Record<string, string> = {
  oauth_failed: 'Authentication failed. Please try again or use a different login method.',
  no_email:
    "We couldn't retrieve your email address. Please ensure your email is visible in your provider settings and try again.",
  invalid_provider: 'Invalid authentication provider. Please use one of the supported providers.',
  email_unverified:
    "Your sign-in provider did not confirm your email address, so we can't create an account from it. Please sign up with your email and a password instead.",
  account_disabled: 'This account has been deactivated. Please contact an administrator.',
  registration_blocked: 'This account cannot register here.',
  account_mismatch:
    'This email is already registered with a different login method. Please use your original login method.',
};

export function clearStoredSession(): void {
  localStorage.removeItem('access_token');
  localStorage.removeItem('email');
  localStorage.removeItem('username'); // left by servers before 0.4
}

// A password change ends every older session; the server returns a new token for this one.
export function storeToken(token: string): void {
  localStorage.setItem('access_token', token);
}

// Signed in (password, sign-up or OAuth): keep the token and the email for the next visit.
export function storeSession(token: string, email: string): void {
  storeToken(token);
  localStorage.setItem('email', email);
  localStorage.removeItem('username'); // left by versions before 0.4
}

function clearUrlFragment(): void {
  window.history.replaceState({}, document.title, window.location.pathname);
}

async function signInWithFragmentToken(token: string, fragmentEmail: string | null) {
  try {
    // Validate the token before storing it; /auth/me also tells us the email if the fragment had none
    const response = await fetch('/auth/me', { headers: { Authorization: `Bearer ${token}` } });
    const email = fragmentEmail ?? (response.ok ? (await response.json()).email : null);
    if (response.ok && email) return { kind: 'signed-in', token, email, fresh: true } as const;
    return { kind: 'error', message: 'OAuth login failed: invalid or expired token' } as const;
  } catch {
    return { kind: 'error', message: 'OAuth login failed: unable to verify token' } as const;
  }
}

async function restoreStoredSession(): Promise<StartupOutcome> {
  const token = localStorage.getItem('access_token');
  const email = localStorage.getItem('email');
  if (!token || !email) return { kind: 'none' };
  try {
    await fetchMe(token); // throws when the token is invalid or expired
    return { kind: 'signed-in', token, email, fresh: false };
  } catch {
    // Invalid token, network or other errors: clear potentially stale credentials
    clearStoredSession();
    return { kind: 'none' };
  }
}

// Work out how the page starts: an email-confirmation link, an OAuth redirect (token in the URL fragment, which is
// more secure than query params), a stored session, or nothing.
export async function resolveStartup(): Promise<StartupOutcome> {
  const hashParams = new URLSearchParams(window.location.hash.substring(1));
  const verifyToken = hashParams.get('verify-email');
  const oauthError = hashParams.get('error');
  const tokenFromUrl = hashParams.get('token');

  if (verifyToken) {
    clearUrlFragment(); // the token lives in memory from here on, not in the address bar or the history
    return { kind: 'confirm-email', token: verifyToken };
  }

  if (oauthError) {
    clearUrlFragment();
    return {
      kind: 'error',
      message: oauthErrorMessages[oauthError] || `OAuth login failed: ${oauthError}`,
    };
  }

  if (tokenFromUrl) {
    clearUrlFragment(); // the token must not linger in the address bar or the history
    return signInWithFragmentToken(tokenFromUrl, hashParams.get('email'));
  }

  return restoreStoredSession();
}

// Confirm an address with the password its owner chose; resolves to what to tell them. Throws when the link is no good.
export async function confirmEmailAddress(token: string, password: string): Promise<string> {
  await verifyEmail(token, password);
  return 'Your email is confirmed. You can sign in once an administrator approves it.';
}

// Learn whether this user is an admin, must reset their password, or is waiting for approval.
export async function loadAccount(token: string): Promise<AccountState> {
  const me = await fetchMe(token);
  return {
    isAdmin: me.is_superuser,
    mustChangePassword: me.must_change_password,
    isPending: me.approval === 'pending' && !me.is_superuser,
  };
}

// The caller adopts the returned token (adoptToken), which also stores it.
export async function changeSessionPassword(
  token: string,
  current: string,
  next: string
): Promise<string> {
  return (await changePassword(token, current, next)).access_token;
}
