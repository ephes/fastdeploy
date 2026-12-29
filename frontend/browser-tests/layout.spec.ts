import { test, expect, type Page } from '@playwright/test';

const services = Array.from({ length: 30 }, (_, index) => ({ id: index + 1, name: `fixture-${index + 1}`, data: {} }));
const running = { id: 1, service_id: 1, origin: 'fixture', user: 'synthetic', started: '2026-11-01T00:00:00Z', finished: null };
const step = { id: 1, deployment_id: 1, name: 'first', state: 'running', message: '', started: running.started, finished: null };

async function login(page: Page, token = 'synthetic') {
  const headers = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'authorization,content-type',
    'Access-Control-Allow-Methods': 'GET,POST,OPTIONS',
  };
  const answers: Record<string, unknown> = {
    '/token': { access_token: token }, '/services/': services, '/deployments/': [running], '/steps/': [step],
  };
  await page.route('http://localhost:8000/**', route => route.request().method() === 'OPTIONS'
    ? route.fulfill({ status: 204, headers })
    : route.fulfill({ headers, json: answers[new URL(route.request().url()).pathname] ?? [] }));
  await page.routeWebSocket('ws://localhost:8000/**', ws =>
    ws.onMessage(() => ws.send('{"type":"authentication","status":"success"}')));
  await page.goto('/login');
  await page.getByLabel('Username', { exact: true }).fill('synthetic');
  await page.getByLabel('Password', { exact: true }).fill('synthetic');
  await page.getByLabel('Password', { exact: true }).press('Enter');
}

test('the follow checkbox keeps its native size beside a one-line label', async ({ page }) => {
  await login(page);
  await page.getByRole('link', { name: 'Watch deployment 1 live', exact: true }).click();
  const checkbox = page.getByRole('checkbox', { name: 'Follow the running step' });
  const box = (await checkbox.boundingBox())!;
  expect(box.width).toBeLessThan(24);
  expect(box.height).toBeLessThan(24);
  expect((await page.locator('label.follow').boundingBox())!.height).toBeLessThan(30);
});

test('controls focused backwards from the end of the page stay clear of the sticky header', async ({ page, browserName }) => {
  await login(page);
  await page.getByRole('button', { name: 'Delete fixture-30', exact: true }).focus();
  const covered: string[] = [];
  let visited = 0;
  // up to the header's own controls; WebKit reaches buttons and links only with Alt
  const back = browserName === 'webkit' ? 'Alt+Shift+Tab' : 'Shift+Tab';
  for (; visited < 200; visited++) {
    await page.keyboard.press(back);
    const stop = await page.evaluate(() => {
      const focused = document.activeElement!;
      const header = document.querySelector('.masthead')!;
      if (header.contains(focused) || focused === document.body) return null;
      return {
        name: focused.getAttribute('aria-label') ?? focused.tagName,
        covered: focused.getBoundingClientRect().top < header.getBoundingClientRect().bottom,
      };
    });
    if (!stop) break;
    // WebKit scrolls a text field to its caret and ignores scroll-padding
    if (stop.covered && !(browserName === 'webkit' && stop.name === 'INPUT')) covered.push(stop.name);
  }
  expect(visited).toBeGreaterThan(50);
  expect(covered).toEqual([]);
});

test('the session bar asks for the password only', async ({ page }) => {
  const claims = btoa(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 60 }));
  await login(page, `synthetic.${claims}.synthetic`);
  const bar = page.getByRole('region', { name: 'Your session ends in' });
  await expect(bar.getByLabel('Password', { exact: true })).toBeVisible();
  // present for password managers, not for the eye or a screen reader
  await expect(bar.locator('input[name="username"]')).toHaveValue('synthetic');
  await expect(bar.locator('input[name="username"]')).toBeHidden();
});
