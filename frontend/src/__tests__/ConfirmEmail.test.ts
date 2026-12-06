import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';
import ConfirmEmail from '../components/ConfirmEmail.svelte';

async function fill(password: string, repeat: string) {
  await fireEvent.input(screen.getByLabelText('Password'), { target: { value: password } });
  await fireEvent.input(screen.getByLabelText('Repeat password'), { target: { value: repeat } });
  await fireEvent.submit(screen.getByRole('button', { name: /confirm/i }).closest('form')!);
}

describe('ConfirmEmail form', () => {
  it('asks the person confirming to choose their password', () => {
    render(ConfirmEmail, { onsubmit: vi.fn() });
    expect(screen.getByRole('heading', { name: /choose your password/i })).toBeTruthy();
  });

  it('rejects a short password without calling the server', async () => {
    const onsubmit = vi.fn();
    render(ConfirmEmail, { onsubmit });
    await fill('short', 'short');
    expect((await screen.findByRole('alert')).textContent).toContain('at least 8 characters');
    expect(onsubmit).not.toHaveBeenCalled();
  });

  it('rejects two different passwords', async () => {
    const onsubmit = vi.fn();
    render(ConfirmEmail, { onsubmit });
    await fill('long-enough-1', 'long-enough-2');
    expect((await screen.findByRole('alert')).textContent).toContain('do not match');
    expect(onsubmit).not.toHaveBeenCalled();
  });

  it('hands the chosen password over', async () => {
    const onsubmit = vi.fn().mockResolvedValue(undefined);
    render(ConfirmEmail, { onsubmit });
    await fill('long-enough-1', 'long-enough-1');
    expect(onsubmit).toHaveBeenCalledWith('long-enough-1');
  });

  it('shows why confirming failed', async () => {
    const onsubmit = vi.fn().mockRejectedValue(new Error('This link is not valid or has expired.'));
    render(ConfirmEmail, { onsubmit });
    await fill('long-enough-1', 'long-enough-1');
    expect((await screen.findByRole('alert')).textContent).toContain('not valid or has expired');
  });
});
