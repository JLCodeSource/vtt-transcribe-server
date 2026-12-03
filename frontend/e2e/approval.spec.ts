import { test, expect, type Page } from '@playwright/test';

/**
 * Account approval in the browser, against stubbed API routes: a pending account sees the waiting screen, and an
 * administrator approves, rejects and blocks requests from the Admin page.
 */

const json = (body: unknown) => ({
  status: 200,
  contentType: 'application/json',
  body: JSON.stringify(body),
});

async function signedInAs(page: Page, me: Record<string, unknown>) {
  await page.route('**/auth/me', (route) => route.fulfill(json(me)));
  await page.route('**/oauth/providers', (route) => route.fulfill(json({ providers: [] })));
  await page.route('**/api/engines', (route) => route.fulfill(json({ engines: [] })));
  await page.route('**/api/profile', (route) =>
    route.fulfill(json({ email: me.email, default_options: {} }))
  );
  await page.addInitScript((email) => {
    window.localStorage.setItem('access_token', 'e2e-test-token');
    window.localStorage.setItem('email', email);
  }, String(me.email));
}

test('a pending account waits, and gets in once approved', async ({ page }) => {
  const me = {
    email: 'carol@example.com',
    is_superuser: false,
    must_change_password: false,
    approval: 'pending',
  };
  await signedInAs(page, me);
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Waiting for approval' })).toBeVisible({
    timeout: 15000,
  });
  await expect(page.getByText('carol@example.com')).toBeVisible();

  me.approval = 'approved';
  await page.getByRole('button', { name: 'Check again' }).click();
  await expect(page.getByText(/Drop your video or audio files here/i)).toBeVisible();
});

test('an administrator approves, rejects and blocks requests', async ({ page }) => {
  await signedInAs(page, {
    email: 'admin@example.com',
    is_superuser: true,
    must_change_password: false,
    approval: 'approved',
  });
  let waiting = [
    {
      id: 4,
      email: 'carol@example.com',
      provider: 'password',
      requested_at: '2026-12-01T09:30:00Z',
    },
    { id: 5, email: 'dave@example.com', provider: 'google', requested_at: '2026-12-02T10:00:00Z' },
    { id: 6, email: 'erin@example.com', provider: 'github', requested_at: '2026-12-03T11:00:00Z' },
  ];
  const decided: string[] = [];
  await page.route('**/admin/requests', (route) =>
    route.fulfill(json({ count: waiting.length, requests: waiting }))
  );
  await page.route('**/admin/requests/*/*', (route) => {
    const [, , , id, action] = new URL(route.request().url()).pathname.split('/');
    decided.push(`${action} ${id}`);
    waiting = waiting.filter((r) => String(r.id) !== id);
    return action === 'approve'
      ? route.fulfill(json({ id: Number(id), approval: 'approved' }))
      : route.fulfill({ status: 204 });
  });
  await page.route('**/admin/users?*', (route) => route.fulfill(json({ total: 0, users: [] })));
  page.on('dialog', (dialog) => dialog.accept());

  await page.goto('/');
  await page.getByRole('button', { name: 'Admin' }).click();
  await expect(page.getByRole('heading', { name: 'Pending requests (3)' })).toBeVisible();

  await page.getByRole('button', { name: 'Approve carol@example.com' }).click();
  await expect(page.getByRole('heading', { name: 'Pending requests (2)' })).toBeVisible();
  await page.getByRole('button', { name: 'Reject dave@example.com' }).click();
  await expect(page.getByRole('heading', { name: 'Pending requests (1)' })).toBeVisible();
  await page.getByRole('button', { name: 'Block erin@example.com' }).click();
  await expect(page.getByText('No one is waiting for approval.')).toBeVisible();
  expect(decided).toEqual(['approve 4', 'reject 5', 'block 6']);
});
