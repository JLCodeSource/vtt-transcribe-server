import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';
import ChangePassword from '../components/ChangePassword.svelte';

async function fill(next: string, confirm: string) {
  await fireEvent.input(screen.getByLabelText(/current password|temporary password/i), {
    target: { value: 'old-password' },
  });
  await fireEvent.input(screen.getByLabelText('New password'), { target: { value: next } });
  await fireEvent.input(screen.getByLabelText('Repeat new password'), {
    target: { value: confirm },
  });
  await fireEvent.submit(screen.getByRole('button', { name: 'Change password' }).closest('form')!);
}

describe('ChangePassword form', () => {
  it('rejects a short new password without calling the server', async () => {
    const onsubmit = vi.fn();
    render(ChangePassword, { onsubmit });
    await fill('short', 'short');
    expect((await screen.findByRole('alert')).textContent).toContain('at least 8 characters');
    expect(onsubmit).not.toHaveBeenCalled();
  });

  it('rejects two different new passwords', async () => {
    const onsubmit = vi.fn();
    render(ChangePassword, { onsubmit });
    await fill('long-enough-1', 'long-enough-2');
    expect((await screen.findByRole('alert')).textContent).toContain('do not match');
    expect(onsubmit).not.toHaveBeenCalled();
  });

  it('shows the error message when the change fails', async () => {
    const onsubmit = vi.fn().mockRejectedValue(new Error('Current password is wrong'));
    render(ChangePassword, { onsubmit });
    await fill('long-enough-1', 'long-enough-1');
    expect((await screen.findByRole('alert')).textContent).toContain('Current password is wrong');
    expect(onsubmit).toHaveBeenCalledWith('old-password', 'long-enough-1');
  });

  it('falls back to a generic message when the failure is not an Error', async () => {
    const onsubmit = vi.fn().mockRejectedValue('boom');
    render(ChangePassword, { onsubmit });
    await fill('long-enough-1', 'long-enough-1');
    expect((await screen.findByRole('alert')).textContent).toContain(
      'Could not change the password.'
    );
  });

  it('explains a forced change and offers to sign out', async () => {
    const onlogout = vi.fn();
    render(ChangePassword, { forced: true, onsubmit: vi.fn(), onlogout });
    expect(screen.getByText('Choose a new password')).toBeTruthy();
    expect(screen.getByLabelText('Temporary password')).toBeTruthy();
    await fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await waitFor(() => expect(onlogout).toHaveBeenCalled());
  });

  it('has no sign-out button without a handler', () => {
    render(ChangePassword, { onsubmit: vi.fn() });
    expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull();
  });
});
