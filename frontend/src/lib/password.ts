// The rules both password forms check before they ask the server: long enough, and typed twice the same.
export const MIN_PASSWORD_LENGTH = 8;

/** Why `password` (typed again as `repeat`) cannot be used, or '' when it can. `label` names it in the message. */
export function passwordProblem(password: string, repeat: string, label: string): string {
  if (password.length < MIN_PASSWORD_LENGTH) {
    return `The ${label} must be at least ${MIN_PASSWORD_LENGTH} characters.`;
  }
  if (password !== repeat) return `The ${label}s do not match.`;
  return '';
}
