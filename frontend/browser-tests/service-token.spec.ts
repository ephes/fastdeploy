import { test, expect } from '@playwright/test';

test('native token form validates lifetime and submits valid boundaries with Enter', async ({ page }) => {
  const issued: number[] = [];
  const headers = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'authorization,content-type',
    'Access-Control-Allow-Methods': 'GET,POST,OPTIONS',
  };
  await page.route('http://localhost:8000/**', async route => {
    const request = route.request();
    if (request.method() === 'OPTIONS') {
      await route.fulfill({ status: 204, headers });
      return;
    }
    let json: unknown = [];
    switch (new URL(request.url()).pathname) {
      case '/token': json = { access_token: 'synthetic-access-token' }; break;
      case '/services/': json = [{ id: 1, name: 'fixture', data: {} }]; break;
      case '/frontend-config': json = { service_token_max_expire_days: 90 }; break;
      case '/service-token':
        issued.push(request.postDataJSON().expiration_in_days);
        json = { service_token: 'synthetic-service-token', token_type: 'bearer' };
        break;
    }
    await route.fulfill({ headers, json });
  });
  await page.routeWebSocket('ws://localhost:8000/**', ws =>
    ws.onMessage(() => ws.send('{"type":"authentication","status":"success"}')));
  await page.goto('/login');
  await page.getByLabel('Username', { exact: true }).fill('fixture-user');
  await page.getByLabel('Password', { exact: true }).fill('fixture-password');
  await page.getByLabel('Password', { exact: true }).press('Enter');
  await page.getByRole('link', { name: 'Service token for fixture', exact: true }).click();

  await page.getByLabel('Origin').fill('fixture');
  const days = page.getByLabel('Expiration in days');
  for (const invalid of ['', '0', '1.5', '91']) {
    await days.fill(invalid);
    await days.press('Enter');
    await expect(days).toHaveAttribute('aria-invalid', 'true');
    await expect(days).toHaveAccessibleDescription('Enter a whole number from 1 to 90.');
    expect(issued).toEqual([]);
  }
  for (const valid of [1, 90]) {
    await days.fill(String(valid));
    await days.press('Enter');
    await expect.poll(() => issued.at(-1)).toBe(valid);
    await expect(page.getByText('synthetic-service-token')).toBeVisible();
  }
  expect(issued).toEqual([1, 90]);
});
