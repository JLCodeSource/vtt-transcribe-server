// Auth and session logic for App.svelte. Stub: the tests in src/__tests__/session.test.ts drive the real thing.

export type StartupOutcome =
  | { kind: 'none' }
  | { kind: 'signed-in'; token: string; email: string; fresh: boolean }
  | { kind: 'notice'; message: string }
  | { kind: 'error'; message: string };

export interface AccountState {
  isAdmin: boolean;
  mustChangePassword: boolean;
  isPending: boolean;
}

export function clearStoredSession(): void {}

export function storeToken(token: string): void {
  void token;
}

export function storeSession(token: string, email: string): void {
  void token;
  void email;
}

export async function resolveStartup(): Promise<StartupOutcome> {
  return { kind: 'none' };
}

export async function loadAccount(token: string): Promise<AccountState> {
  void token;
  return { isAdmin: false, mustChangePassword: false, isPending: false };
}

export async function changeSessionPassword(
  token: string,
  current: string,
  next: string
): Promise<string> {
  void token;
  void current;
  void next;
  return '';
}
