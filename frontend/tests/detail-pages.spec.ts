import type { Deployment, ServiceWithId, Step } from '../src/typings';
import { vi } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';
import Login from '../src/components/Login.vue';
import ServiceDetail from '../src/components/ServiceDetail.vue';
import DeploymentDetail from '../src/components/DeploymentDetail.vue';
import { useAuth } from '../src/stores/auth';
import { useServices } from '../src/stores/service';
import { useDeployments } from '../src/stores/deployment';
import { useSteps } from '../src/stores/step';
import { useWebsocketStore } from '../src/stores/websocket';
import { createWebsocketClient } from '../src/websocket';

afterEach(() => vi.restoreAllMocks());

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

async function setup(component: any, path: string) {
  if (component === ServiceDetail) {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      new Response(JSON.stringify({ service_token_max_expire_days: 90 })));
  }
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/login', component: Login }, { path: '/', component: { template: '<p>Home</p>' } },
    { path: '/services/:id', component: ServiceDetail },
    { path: '/deployments/:id', component: DeploymentDetail },
    { path: '/deployments', component: { template: '<p>History</p>' } },
  ] });
  // Detail pages opened without their row load it; keep tests off any local backend.
  useDeployments().client = { get: vi.fn().mockResolvedValue([]) } as any;
  await router.push(path);
  await router.isReady();
  return { router, mount: (options: Record<string, unknown> = {}) => mount(component, { ...options, global: { plugins: [pinia, router] } }) };
}

it('labels a native credential form, suppresses duplicate submit, announces failure and allows retry', async () => {
  const page = await setup(Login, '/login');
  const auth = useAuth();
  const pending = deferred<void>();
  const login = vi.spyOn(auth, 'login').mockImplementationOnce(async () => {
    await pending.promise; auth.errorMessage = 'Invalid username or password';
  }).mockImplementationOnce(async () => { auth.accessToken = 'synthetic-token'; });
  const wrapper = page.mount();
  expect(wrapper.get('label[for="username"]').text()).toBe('Username');
  expect(wrapper.get('label[for="password"]').text()).toBe('Password');
  expect(wrapper.get('#username').attributes('autocomplete')).toBe('username');
  expect(wrapper.get('#password').attributes('autocomplete')).toBe('current-password');
  await wrapper.get('#username').setValue('fixture-user');
  await wrapper.get('#password').setValue('fixture-password');
  await wrapper.get('form').trigger('submit');
  await wrapper.get('form').trigger('submit');
  expect(login).toHaveBeenCalledTimes(1);
  expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeDefined();
  pending.resolve(); await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('Invalid username or password');
  expect(wrapper.get('#username').attributes('aria-describedby')).toBe('login-error');
  expect((wrapper.get('#password').element as HTMLInputElement).value).toBe('fixture-password');
  await wrapper.get('form').trigger('submit'); await flushPromises();
  expect(login).toHaveBeenCalledTimes(2);
  expect(page.router.currentRoute.value.path).toBe('/');
  wrapper.unmount();
});

it('reacts to late services and route changes and fences an old token response', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.servicesLoading = true;
  const old = deferred<unknown>();
  store.client = { post: vi.fn().mockReturnValueOnce(old.promise).mockResolvedValueOnce({
    service_token: 'current-token', token_type: 'bearer',
  }) } as any;
  const fetch = vi.spyOn(store, 'fetchServiceToken');
  const wrapper = page.mount();
  expect(wrapper.text()).toContain('Loading service');
  store.services = { 1: { id: 1, name: 'first', data: {} }, 2: { id: 2, name: 'second', data: {} } };
  store.servicesLoading = false; await flushPromises();
  expect(wrapper.text()).toContain('first');
  expect(wrapper.get('label[for="token-origin"]').text()).toContain('Origin');
  await wrapper.get('#token-origin').setValue('fixture');
  await wrapper.get('form').trigger('submit');
  await page.router.push('/services/2'); await flushPromises();
  expect(wrapper.text()).toContain('second');
  expect(wrapper.text()).not.toContain('first');
  old.resolve({ service_token: 'old-token', token_type: 'bearer' }); await flushPromises();
  expect(wrapper.text()).not.toContain('old-token');
  await wrapper.get('#token-origin').setValue('new-origin');
  await wrapper.get('form').trigger('submit'); await flushPromises();
  expect(fetch).toHaveBeenLastCalledWith('second', 'new-origin', 7, expect.any(Function));
  expect(wrapper.text()).toContain('current-token');
  await page.router.push('/services/9'); await flushPromises();
  expect(wrapper.text()).toContain('Service not found');
  expect(wrapper.text()).not.toContain('current-token');
  wrapper.unmount();
});

it.each([false, true])('recovers from a failed inventory read on the detail page (cached: %s)', async (cached) => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  if (cached) store.services[1] = { id: 1, name: 'previous', data: {} };
  const retry = deferred<unknown>();
  const get = vi.fn().mockRejectedValueOnce(new Error('offline')).mockReturnValueOnce(retry.promise);
  store.client = { get } as any;
  await store.fetchServices();
  const wrapper = page.mount();
  expect(wrapper.get('[role="alert"]').text()).toContain('Could not load services');
  expect(wrapper.text().includes('last known')).toBe(cached);
  expect(wrapper.get('h1').text()).toBe(cached ? 'previous' : 'Service 1');
  expect(wrapper.text()).not.toContain('Service not found');

  const button = wrapper.get('button');
  expect(button.text()).toBe('Retry services');
  await Promise.all([button.trigger('click'), button.trigger('click')]);
  expect(get.mock.calls).toEqual([['services/'], ['services/']]);
  expect(wrapper.text()).toContain('Loading service');
  retry.resolve([{ id: 1, name: 'current', data: {} }]);
  await flushPromises();
  expect(wrapper.get('h1').text()).toBe('current');
  expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  wrapper.unmount();
});

it('returns focus to Retry services when the retry fails again, unless focus moved', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  const second = deferred<unknown>();
  const third = deferred<unknown>();
  store.client = { get: vi.fn()
    .mockRejectedValueOnce(new Error('offline'))
    .mockReturnValueOnce(second.promise)
    .mockReturnValueOnce(third.promise) } as any;
  await store.fetchServices();
  const wrapper = page.mount({ attachTo: document.body });
  try {
    const retry = () => wrapper.get<HTMLButtonElement>('button');
    retry().element.focus();
    await retry().trigger('click');
    expect(wrapper.find('button').exists()).toBe(false);
    second.reject(new Error('offline'));
    await flushPromises();
    expect(document.activeElement).toBe(retry().element);

    await retry().trigger('click');
    const elsewhere = document.createElement('input');
    document.body.append(elsewhere);
    elsewhere.focus();
    third.reject(new Error('offline'));
    await flushPromises();
    expect(retry().text()).toBe('Retry services');
    expect(document.activeElement).toBe(elsewhere);
    elsewhere.remove();
  } finally {
    wrapper.unmount();
  }
});

it('removes a cached service after retry confirms it is absent', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.services[1] = { id: 1, name: 'previous', data: {} };
  store.client = { get: vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([]) } as any;
  await store.fetchServices();
  const wrapper = page.mount();
  await wrapper.get('button').trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('Service not found');
  expect(wrapper.text()).not.toContain('previous');
  expect(wrapper.find('form').exists()).toBe(false);
  expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  wrapper.unmount();
});

it('shows the current route and clears the previous token when navigating during a retry', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.services[1] = { id: 1, name: 'first', data: {} };
  const retry = deferred<unknown>();
  const get = vi.fn().mockRejectedValueOnce(new Error('offline')).mockReturnValueOnce(retry.promise);
  store.client = { get } as any;
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('first-token');
  const wrapper = page.mount();
  await flushPromises();
  await wrapper.get('form').trigger('submit');
  await flushPromises();
  expect(wrapper.get('pre').text()).toBe('first-token');
  await store.fetchServices();
  await wrapper.get('button').trigger('click');
  await page.router.push('/services/2');
  retry.resolve([{ id: 1, name: 'first', data: {} }, { id: 2, name: 'second', data: {} }]);
  await flushPromises();
  expect(wrapper.get('h1').text()).toBe('second');
  expect(wrapper.find('pre').exists()).toBe(false);
  expect(get).toHaveBeenCalledTimes(2);
  wrapper.unmount();
});

it('retires pending and displayed tokens when the service changes at the same route', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.services[1] = { id: 1, name: 'first', data: {} };
  const old = deferred<unknown>();
  const current = deferred<unknown>();
  const post = vi.fn().mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
  store.client = { post } as any;
  const wrapper = page.mount();
  await flushPromises();

  await wrapper.get('form').trigger('submit');
  store.onMessage({ type: 'service', id: 1, deleted: true } as Pick<ServiceWithId, "type" | "id" | "deleted">);
  store.onMessage({ type: 'service', id: 1, name: 'replacement', data: {} } as ServiceWithId);
  await flushPromises();
  expect(wrapper.get('button').attributes('disabled')).toBeUndefined();
  await wrapper.get('form').trigger('submit');

  old.resolve({ service_token: 'obsolete-token', token_type: 'bearer' });
  await flushPromises();
  expect(wrapper.find('pre').exists()).toBe(false);
  expect(wrapper.get('button').attributes('disabled')).toBeDefined();

  store.onMessage({ type: 'service', id: 1, name: 'replacement', data: { updated: true } } as ServiceWithId);
  current.resolve({ service_token: 'current-token', token_type: 'bearer' });
  await flushPromises();
  expect(wrapper.get('pre').text()).toBe('current-token');
  store.onMessage({ type: 'service', id: 1, name: 'another-service', data: {} } as ServiceWithId);
  await flushPromises();
  expect(wrapper.find('pre').exists()).toBe(false);
  wrapper.unmount();
});

it('keeps deployment metadata, steps, loading, error and retry scoped to the current route', async () => {
  const page = await setup(DeploymentDetail, '/deployments/1');
  const deployments = useDeployments();
  deployments.deployments = { 1: { id: 1, origin: 'first' }, 2: { id: 2, origin: 'second' } } as any;
  const steps = useSteps();
  const one = deferred<void>(); const two = deferred<void>();
  const fetch = vi.spyOn(steps, 'fetchStepsFromDeployment').mockResolvedValue(undefined)
    .mockReturnValueOnce(one.promise).mockReturnValueOnce(two.promise)
    .mockRejectedValueOnce(new Error('synthetic-secret')).mockResolvedValueOnce();
  steps.addStep({ id: 1, deploymentId: 1, name: 'first-step', state: 'pending' } as any);
  steps.addStep({ id: 2, deploymentId: 2, name: 'second-step', state: 'pending' } as any);
  const wrapper = page.mount();
  expect(wrapper.text()).toContain('Loading steps');
  await page.router.push('/deployments/2'); await flushPromises();
  one.resolve(); await flushPromises();
  expect(wrapper.text()).toContain('Deployment ID: 2');
  expect(wrapper.text()).toContain('second');
  expect(wrapper.text()).not.toContain('first-step');
  expect(wrapper.text()).toContain('Loading steps');
  two.resolve(); await flushPromises();
  expect(wrapper.text()).toContain('second-step');
  await page.router.push('/deployments/1'); await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('Could not load');
  expect(wrapper.text()).not.toContain('synthetic-secret');
  await wrapper.get('button').trigger('click'); await flushPromises();
  expect(fetch.mock.calls.map(([id]) => id)).toEqual([1, 2, 1, 1]);
  expect(wrapper.text()).toContain('first-step');
  await page.router.push('/deployments/9'); await flushPromises();
  expect(wrapper.text()).toContain('Deployment not found');
  wrapper.unmount();
});


it('shows current token failure feedback without stale service details', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.services[1] = { id: 1, name: 'fixture-service', data: {} };
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue(null);
  const wrapper = page.mount();
  await flushPromises();
  await wrapper.get('form').trigger('submit'); await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('Could not issue');
  expect(wrapper.get('button').attributes('disabled')).toBeUndefined();
  wrapper.unmount();
});

it.each(['/deployments/2', '/'])('cancels a delayed step inventory when navigating to %s', async (destination) => {
  const page = await setup(RouterView, '/deployments/1');
  const store = useSteps();
  const delayed = deferred<unknown>();
  const get = vi.fn().mockReturnValueOnce(delayed.promise).mockResolvedValue([]);
  store.client = { get } as any;
  const wrapper = page.mount();

  expect(store.fetching[1]).toBe(1);
  const signal: AbortSignal = get.mock.calls[0][1].signal;
  await page.router.push(destination);
  await flushPromises();
  const requestsAfterNavigation = get.mock.calls.map(([url]) => url);
  const aborted = signal.aborted;
  const fetching = store.fetching[1];
  const pending = store.pendingFetches[1];

  delayed.resolve(Array.from({ length: 25 }, (_, index) => ({
    id: 25 - index, deployment_id: 1, name: 'obsolete', state: 'success',
    message: '', started: null, finished: null,
  })));
  await flushPromises();
  wrapper.unmount();

  expect(get.mock.calls.map(([url]) => url)).toEqual(requestsAfterNavigation);
  expect(requestsAfterNavigation).toEqual(destination === '/' ? ['steps/?deployment_id=1&limit=25'] :
    ['steps/?deployment_id=1&limit=25', 'steps/?deployment_id=2&limit=25']);
  expect(store.getStepsByDeployment(1)).toEqual([]);
  expect(store.inventoryComplete[1]).toBeFalsy();
  expect(aborted).toBe(true);
  expect(fetching).toBeUndefined();
  expect(pending).toBeUndefined();
});

it('publishes only the latest fetch when revisiting a deployment', async () => {
  const page = await setup(DeploymentDetail, '/deployments/1');
  const store = useSteps();
  const first = deferred<any[]>(); const second = deferred<any[]>(); const latest = deferred<any[]>();
  store.client = { get: vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise).mockReturnValueOnce(latest.promise) } as any;
  const wrapper = page.mount();
  await page.router.push('/deployments/2'); await flushPromises();
  await page.router.push('/deployments/1'); await flushPromises();
  latest.resolve([{ id: 3, deployment_id: 1, name: 'latest', state: 'success', message: '', started: null, finished: null }]); await flushPromises();
  second.resolve([{ id: 2, deployment_id: 2, name: 'second-only', state: 'success', message: '', started: null, finished: null }]);
  first.resolve([{ id: 3, deployment_id: 1, name: 'obsolete', state: 'pending', message: '', started: null, finished: null }]); await flushPromises();
  expect(wrapper.text()).toContain('latest');
  expect(wrapper.text()).not.toContain('obsolete');
  expect(wrapper.text()).not.toContain('second-only');
  expect(store.getStepsByDeployment(2)).toEqual([]);
  wrapper.unmount();
});


it('keeps committed steps and live updates visible when a detail refresh fails', async () => {
  const page = await setup(RouterView, '/deployments/1');
  const store = useSteps();
  const refresh = deferred<unknown>();
  const nextDeployment = deferred<unknown>();
  const initial = { id: 1, deployment_id: 1, name: 'committed-step', state: 'success',
    message: '', started: null, finished: null };
  const live = { id: 2, deployment_id: 1, name: 'live-step', state: 'running',
    message: '', started: null, finished: null };
  const get = vi.fn().mockResolvedValueOnce([initial]).mockReturnValueOnce(refresh.promise)
    .mockResolvedValueOnce([live, initial]).mockReturnValueOnce(nextDeployment.promise);
  store.client = { get } as any;
  useDeployments().client = { get: vi.fn().mockResolvedValue([{ id: 1, service_id: 1,
    started: '2026-12-01T10:00:00Z', finished: null, origin: 'fixture-origin', user: 'fixture-user' }]) } as any;

  const wrapper = page.mount();
  expect(wrapper.get('[role="status"]').text()).toBe('Loading steps…');
  expect(wrapper.find('.list-step').exists()).toBe(false);
  await flushPromises();
  expect(wrapper.get('.list-step').text()).toContain('committed-step');
  await page.router.push('/');
  await page.router.push('/deployments/1');
  await flushPromises();
  expect(wrapper.get('[role="status"]').text()).toBe('Loading steps…');
  expect(wrapper.get('.list-step').text()).toContain('committed-step');
  refresh.reject(new Error('temporary failure'));
  await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('Try again.');
  expect(wrapper.get('.list-step').text()).toContain('committed-step');

  const event: Step = {
    type: 'step', id: 2, deploymentId: 1, name: 'live-step',
    state: 'running', message: '', started: null, finished: null,
  };
  store.onMessage(event);
  await flushPromises();
  expect(wrapper.findAll('.list-step').some(row => row.text().includes('live-step'))).toBe(true);
  await wrapper.get('button').trigger('click');
  await flushPromises();
  expect(get).toHaveBeenCalledTimes(3);
  expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  expect(wrapper.text()).toContain('committed-step');
  expect(wrapper.text()).toContain('live-step');

  await page.router.push('/deployments/2');
  expect(wrapper.get('[role="status"]').text()).toBe('Loading steps…');
  expect(wrapper.find('.list-step').exists()).toBe(false);
  nextDeployment.resolve([]);
  await flushPromises();
  wrapper.unmount();
});

it('shows fixed validation feedback locally and never leaks discarded errors to the list', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.serviceTokenErrorMessage = 'prior-list-error';
  store.services = { 1: { id: 1, name: 'first', data: {} }, 2: { id: 2, name: 'second', data: {} } };
  const old = deferred<any>();
  store.client = { post: vi.fn().mockReturnValueOnce(old.promise).mockRejectedValueOnce({ response: { status: 422 }, body: { detail: 'origin must not be empty' } }) } as any;
  const wrapper = page.mount();
  expect(store.serviceTokenErrorMessage).toBe('');
  await flushPromises();
  await wrapper.get('form').trigger('submit');
  await page.router.push('/services/2'); await flushPromises();
  await wrapper.get('form').trigger('submit'); await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('Check the connection, your permissions and inputs');
  expect(wrapper.text()).not.toContain('origin must not be empty');
  old.reject({ response: { status: 403 }, body: { detail: 'obsolete-first-error' } }); await flushPromises();
  expect(wrapper.text()).not.toContain('obsolete-first-error');
  expect(wrapper.get('[role="alert"]').text()).toContain('Check the connection, your permissions and inputs');
  expect(store.serviceTokenErrorMessage).toBe('');
  await page.router.push('/'); await flushPromises();
  expect(store.serviceTokenErrorMessage).toBe('');
  wrapper.unmount();
});

it.each([false, true])('verifies a live finish once (navigate away: %s)', async (navigateAway) => {
  const page = await setup(DeploymentDetail, '/deployments/1');
  const deployments = useDeployments();
  const steps = useSteps();
  const started = new Date('2026-11-01T00:00:00Z');
  const run: Deployment = { id: 1, serviceId: 1, origin: 'fixture', user: 'fixture',
    type: 'deployment', started, finished: null };
  deployments.deployments[1] = run;
  const inventory = deferred<unknown>();
  const get = vi.fn().mockResolvedValueOnce([]).mockReturnValueOnce(inventory.promise).mockResolvedValue([]);
  steps.client = { get } as any;
  const wrapper = page.mount();
  try {
    await flushPromises();
    expect(wrapper.get('.state').text()).toBe('Running');
    const finished = new Date('2026-11-01T00:00:01Z');
    const finishEvent: Deployment = { ...run, finished };
    deployments.onMessage(finishEvent);
    await flushPromises();
    expect(get).toHaveBeenCalledTimes(2);
    expect(wrapper.get('.state').text()).toBe('Finished');
    deployments.onMessage(finishEvent);
    await flushPromises();
    expect(get).toHaveBeenCalledTimes(2);
    if (navigateAway) {
      await page.router.push('/deployments/2');
      expect(get.mock.calls[1][1].signal.aborted).toBe(true);
    }
    inventory.resolve([{ id: 1, deployment_id: 1, name: 'verified-step', state: 'success',
      message: '', started: started.toISOString(), finished: finished.toISOString() }]);
    await flushPromises();
    if (navigateAway) {
      expect(steps.getStepsByDeployment(1)).toEqual([]);
      expect(wrapper.text()).not.toContain('verified-step');
    } else {
      expect(wrapper.get('.state').text()).toBe('Succeeded');
    }
  } finally {
    wrapper.unmount();
  }
});

it.each([1, 30, 180])('uses the configured token lifetime limit of %i days', async (maximum) => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.services[1] = { id: 1, name: 'fixture-service', data: {} };
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    new Response(JSON.stringify({ service_token_max_expire_days: maximum })),
  );
  const issue = vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('synthetic-token');
  const wrapper = page.mount();
  try {
    await flushPromises();
    const days = wrapper.get<HTMLInputElement>('#token-days');
    expect(days.attributes('max')).toBe(String(maximum));
    expect(fetch).toHaveBeenCalledWith('http://localhost:8000/frontend-config', expect.any(Object));
    expect(days.element.value).toBe(String(Math.min(7, maximum)));
    await days.setValue(maximum);
    await wrapper.get('form').trigger('submit');
    expect(issue).toHaveBeenCalledWith('fixture-service', '', maximum, expect.any(Function));
  } finally {
    wrapper.unmount();
  }
});

it('blocks invalid lifetimes locally and submits both integer boundaries', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.services[1] = { id: 1, name: 'fixture-service', data: {} };
  const issue = vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('synthetic-token');
  const wrapper = page.mount();
  try {
    await flushPromises();
    const days = wrapper.get<HTMLInputElement>('#token-days');
    for (const invalid of ['', '0', '1.5', '91']) {
      await days.setValue(invalid);
      // Exercise the handler even when the test dispatch bypasses browser validation.
      await wrapper.get('form').trigger('submit');
      expect(issue).not.toHaveBeenCalled();
      expect(days.attributes('aria-invalid')).toBe('true');
      expect(wrapper.get('#token-days-error').text()).toContain('1 to 90');
    }
    for (const valid of [1, 90]) {
      await days.setValue(valid);
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(issue).toHaveBeenLastCalledWith('fixture-service', '', valid, expect.any(Function));
      expect(wrapper.find('#token-days-error').exists()).toBe(false);
    }
    expect(issue).toHaveBeenCalledTimes(2);
  } finally {
    wrapper.unmount();
  }
});

it('waits for valid server policy before offering the token form and allows retry', async () => {
  const page = await setup(ServiceDetail, '/services/1');
  useServices().services[1] = { id: 1, name: 'fixture-service', data: {} };
  vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(new Response(JSON.stringify({ service_token_max_expire_days: '90' })))
    .mockResolvedValueOnce(new Response(JSON.stringify({ service_token_max_expire_days: 1 })));
  const wrapper = page.mount();
  try {
    expect(wrapper.get('[role="status"]').text()).toContain('Loading service token policy');
    await flushPromises();
    expect(wrapper.find('form').exists()).toBe(false);
    expect(wrapper.get('[role="alert"]').text()).toContain('Could not load');
    await wrapper.get('button').trigger('click');
    await flushPromises();
    expect(wrapper.get<HTMLInputElement>('#token-days').element.value).toBe('1');
  } finally {
    wrapper.unmount();
  }
});

describe('deployment detail opened without its record (reload, bookmark)', () => {
  const row = (id: number, finished: string | null = null) => ({
    id, service_id: 3, started: '2026-12-01T10:00:00Z', finished, origin: 'fixture-origin', user: 'fixture-user',
  });

  async function open(path: string, get: (url: string) => Promise<unknown>) {
    const page = await setup(DeploymentDetail, path);
    useDeployments().client = { get: vi.fn(get) } as any;
    vi.spyOn(useSteps(), 'fetchStepsFromDeployment').mockResolvedValue(undefined);
    return { page, wrapper: page.mount() };
  }

  it('loads the record through the history endpoint and shows its metadata', async () => {
    const { wrapper } = await open('/deployments/5', async () => [row(5, '2026-12-01T10:01:00Z')]);
    expect(wrapper.text()).not.toContain('Deployment not found');
    await flushPromises();
    expect(useDeployments().client.get).toHaveBeenCalledWith('deployments/?limit=1&before_id=6');
    expect(wrapper.text()).toContain('fixture-user');
    expect(wrapper.text()).not.toContain('Deployment not found');
    expect(useDeployments().deployments[5].finished).toBeInstanceOf(Date);
    expect(useDeployments().historyIds).toEqual([]);
    wrapper.unmount();
  });

  it('says not found when the server has no such deployment', async () => {
    const { wrapper } = await open('/deployments/5', async () => [row(4)]);
    await flushPromises();
    expect(useDeployments().deployments[4]).toBeUndefined();
    expect(wrapper.text()).toContain('Deployment not found');
    wrapper.unmount();
  });

  it('reports a failed or invalid response without its content', async () => {
    const { wrapper } = await open('/deployments/5', async () => [{ id: 5, secret: 'synthetic-secret' }]);
    await flushPromises();
    expect(wrapper.text()).toContain("Could not load this deployment's details");
    expect(wrapper.text()).not.toContain('synthetic-secret');
    wrapper.unmount();
  });

  it('lets a live event received meanwhile win over the loaded row', async () => {
    const pending = deferred<unknown>();
    const { wrapper } = await open('/deployments/5', () => pending.promise);
    const store = useDeployments();
    const finished = new Date('2026-12-01T10:02:00Z');
    store.onMessage({ type: 'deployment', id: 5, serviceId: 3, started: new Date('2026-12-01T10:00:00Z'),
      finished, origin: 'event-origin', user: 'event-user' } as any);
    pending.resolve([row(5)]);
    await flushPromises();
    expect(store.deployments[5].finished).toEqual(finished);
    expect(wrapper.text()).toContain('event-user');
    wrapper.unmount();
  });

  it('publishes only the latest request when returning to a deployment', async () => {
    const first = deferred<unknown>(); const latest = deferred<unknown>();
    const responses = [first.promise, Promise.resolve([row(6)]), latest.promise];
    const { page, wrapper } = await open('/deployments/5', () => responses.shift()!);
    await page.router.push('/deployments/6'); await flushPromises();
    await page.router.push('/deployments/5'); await flushPromises();
    latest.resolve([row(5, '2026-12-01T10:01:00Z')]); await flushPromises();
    expect(wrapper.text()).not.toContain('Loading');
    first.resolve([row(5)]); await flushPromises();
    expect(useDeployments().deployments[5].finished).toBeInstanceOf(Date);
    expect(wrapper.text()).toContain('Finished');
    wrapper.unmount();
  });

  it('asks for the newest row without a cursor at the top of the id range', async () => {
    const { wrapper } = await open('/deployments/2147483647', async () => [row(2147483647)]);
    await flushPromises();
    expect(useDeployments().client.get).toHaveBeenCalledWith('deployments/?limit=1');
    expect(wrapper.text()).toContain('fixture-user');
    wrapper.unmount();
  });

  it('shows the confirmed missing deployment instead of the steps error', async () => {
    const page = await setup(DeploymentDetail, '/deployments/5');
    useDeployments().client = { get: vi.fn().mockResolvedValue([]) } as any;
    vi.spyOn(useSteps(), 'fetchStepsFromDeployment').mockRejectedValue(new Error('404'));
    const wrapper = page.mount();
    await flushPromises();
    expect(wrapper.text()).toContain('Deployment not found');
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it('offers the steps retry once a live event supplies a deployment reported missing', async () => {
    const page = await setup(DeploymentDetail, '/deployments/5');
    vi.spyOn(useSteps(), 'fetchStepsFromDeployment').mockRejectedValue(new Error('404'));
    const wrapper = page.mount();
    await flushPromises();
    expect(wrapper.find('[role="alert"]').exists()).toBe(false);
    useDeployments().onMessage({ type: 'deployment', id: 5, serviceId: 3, started: new Date(), finished: null,
      origin: 'event-origin', user: 'event-user' } as any);
    await flushPromises();
    expect(wrapper.text()).toContain('event-user');
    expect(wrapper.get('[role="alert"]').text()).toContain('Try again');
    wrapper.unmount();
  });

  it('keeps the latest request across a reused marker after an older one settles', async () => {
    const store = (await setup(DeploymentDetail, '/deployments/1'), useDeployments());
    const first = deferred<unknown>(); const second = deferred<unknown>(); const third = deferred<unknown>();
    const responses = [first.promise, second.promise, third.promise];
    store.client = { get: vi.fn(() => responses.shift()!) } as any;
    const one = store.fetchDeployment(5);
    const two = store.fetchDeployment(5);
    second.resolve([row(5, '2026-12-01T10:01:00Z')]); await two;
    delete store.deployments[5];
    const three = store.fetchDeployment(5);
    first.resolve([row(5)]); await one;
    expect(store.deployments[5]).toBeUndefined();
    third.resolve([row(5, '2026-12-01T10:03:00Z')]);
    expect(await three).toBe(true);
    expect(store.deployments[5].finished).toEqual(new Date('2026-12-01T10:03:00Z'));
  });

  it('does not request a record that is already loaded', async () => {
    const page = await setup(DeploymentDetail, '/deployments/5');
    const store = useDeployments();
    store.deployments = { 5: { id: 5, serviceId: 3, started: new Date(), finished: null, origin: 'o', user: 'u' } } as any;
    const get = vi.fn();
    store.client = { get } as any;
    vi.spyOn(useSteps(), 'fetchStepsFromDeployment').mockResolvedValue(undefined);
    const wrapper = page.mount();
    await flushPromises();
    expect(get).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it.each(['first authentication', 'reconnect'])('shows a finish missed before the %s for a deployment below the first history page', async (when) => {
    const page = await setup(DeploymentDetail, '/deployments/7');
    const services = useServices(), deployments = useDeployments(), steps = useSteps();
    let finished: string | null = null;
    const get = vi.fn(async (url: string) => {
      if (url === 'deployments/?limit=1&before_id=8') return [row(7, finished)];
      if (url.startsWith('deployments/')) return Array.from({ length: 50 }, (_, index) => row(57 - index, '2026-12-01T10:01:00Z'));
      if (url.startsWith('steps/')) {
        return [{ id: 1, deployment_id: 7, name: 'copy', state: finished ? 'success' : 'running', message: '', started: '2026-12-01T10:00:00Z', finished }];
      }
      return [];
    });
    for (const store of [services, deployments, steps]) store.client = { get } as any;
    const sockets: any[] = [];
    vi.stubGlobal('WebSocket', class { readyState = 1; close() {} constructor() { sockets.push(this); } });
    const client = createWebsocketClient();
    const authenticate = () => sockets.at(-1).onmessage({ data: JSON.stringify({ type: 'authentication', status: 'success' }) });
    const wrapper = page.mount();
    try {
      client.initWebsocketConnection('ws://synthetic', 'token');
      await flushPromises();
      if (when === 'reconnect') {
        authenticate(); await flushPromises();
        client.initWebsocketConnection('ws://synthetic', 'token'); await flushPromises();
      }
      expect(wrapper.get('.badge.state').text()).toBe('Running');

      finished = '2026-12-01T10:02:00Z'; // published while this client was not subscribed
      authenticate(); await flushPromises();
      expect(deployments.historyIds).toHaveLength(50);
      expect(deployments.historyIds).not.toContain(7);
      expect(wrapper.get('.badge.state').text()).toBe('Succeeded');

      get.mockClear(); // a known finish is final
      client.initWebsocketConnection('ws://synthetic', 'token'); await flushPromises();
      authenticate(); await flushPromises();
      expect(get.mock.calls.filter(([url]) => url.startsWith('deployments/?limit=1&'))).toEqual([]);
    } finally {
      client.dispose();
      wrapper.unmount();
      vi.unstubAllGlobals();
    }
  });

  it('says so when an open deployment cannot be loaded again, until its finish is known', async () => {
    let offline = false;
    const { wrapper } = await open('/deployments/5', async () => { if (offline) throw new Error('offline'); return [row(5)]; });
    await flushPromises();
    const notice = "Could not load this deployment's details";
    expect(wrapper.text()).not.toContain(notice);
    offline = true;
    useWebsocketStore().authentication = 'authenticated'; await flushPromises();
    expect(wrapper.get('.badge.state').text()).toBe('Running');
    expect(wrapper.text()).toContain(notice);
    useDeployments().onMessage({ type: 'deployment', id: 5, serviceId: 3, started: new Date('2026-12-01T10:00:00Z'),
      finished: new Date('2026-12-01T10:02:00Z'), origin: 'event-origin', user: 'event-user' } as any);
    await flushPromises();
    expect(wrapper.text()).not.toContain(notice);
    wrapper.unmount();
  });

  it('replaces a record request still pending when the subscription begins', async () => {
    const early = deferred<unknown>(); const later = deferred<unknown>();
    const responses = [early.promise, later.promise];
    const { wrapper } = await open('/deployments/5', () => responses.shift()!);
    useWebsocketStore().authentication = 'authenticated'; await flushPromises();
    early.resolve([row(5)]); await flushPromises();
    expect(wrapper.text()).not.toContain('Deployment not found');
    later.resolve([row(5, '2026-12-01T10:01:00Z')]); await flushPromises();
    expect(wrapper.get('.badge.state').text()).toBe('Finished');
    wrapper.unmount();
  });
});

describe('following the running step', () => {
  function running(deploymentId: number, ...ids: number[]) {
    const steps = useSteps();
    for (const id of ids) {
      steps.addStep({ id, deploymentId, name: `step-${id}`, state: 'running', started: new Date(Date.UTC(2026, 11, 1, 10, 0, id)) } as any);
    }
  }
  async function open(path: string, reduceMotion = false) {
    const page = await setup(DeploymentDetail, path);
    const live = (id: number) => ({ id, serviceId: 3, started: new Date('2026-12-01T10:00:00Z'), finished: null, origin: 'o', user: 'u' });
    useDeployments().deployments = { 1: live(1), 2: live(2) } as any;
    vi.spyOn(useSteps(), 'fetchStepsFromDeployment').mockResolvedValue(undefined);
    vi.spyOn(window, 'matchMedia').mockImplementation(query => ({ matches: reduceMotion && query === '(prefers-reduced-motion: reduce)' }) as any);
    const scroll = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(() => {});
    const wrapper = page.mount({ attachTo: document.body });
    await flushPromises();
    const scrolled = () => scroll.mock.contexts.map((element, index) => [(element as Element).getAttribute('data-step-id'), scroll.mock.calls[index][0]]);
    return { page, wrapper, scroll, scrolled };
  }

  it('links failures in timeline order and keeps focus there as live steps arrive', async () => {
    const { page, wrapper, scroll, scrolled } = await open('/deployments/1');
    const steps = useSteps();
    steps.addStep({ id: 2, deploymentId: 1, name: 'Build', state: 'failure', message: '',
      started: null, finished: new Date(2000) });
    steps.addStep({ id: 9, deploymentId: 1, name: '  ', state: 'failure', message: 'Fetch failed',
      started: null, finished: new Date(1000) });
    running(1, 10, 11, 12, 13, 14);
    await flushPromises();

    const links = wrapper.findAll('nav a');
    expect(links.map(link => link.text())).toEqual(['Step 9', 'Build']);
    for (const [index, id] of [9, 2].entries()) {
      const target = wrapper.get(`[data-step-id="${id}"]`);
      expect(links[index].attributes('href')).toBe('#' + target.attributes('id'));
      await links[index].trigger('click'); // Native links also dispatch click on Enter.
      expect(document.activeElement).toBe(target.element);
      expect(target.attributes('aria-label')).toBe(links[index].text());
      expect(target.get('.name').text()).toBe(links[index].text());
      expect(target.attributes('tabindex')).toBe('-1');
      expect(target.find('pre').exists()).toBe(index === 0);
      if (index === 0) expect(target.get('pre').text()).toBe('Fetch failed');
      expect(scrolled().at(-1)?.[0]).toBe(String(id));
    }
    scroll.mockClear();
    running(1, 15); await flushPromises();
    expect(scroll).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(wrapper.get('[data-step-id="2"]').element);

    useDeployments().deployments[2].finished = new Date();
    useDeployments().deployments[2].result = 'failed';
    await page.router.push('/deployments/2'); await flushPromises();
    expect(wrapper.get('.badge').text()).toBe('Failed');
    expect(wrapper.find('nav').exists()).toBe(false);
    expect(wrapper.find('#step-2').exists()).toBe(false);
    wrapper.unmount();
  });

  it('pauses scrolling on progress and resumes at the current step without moving focus', async () => {
    const { wrapper, scroll, scrolled } = await open('/deployments/1');
    // Five steps rendered together still cause one jump.
    running(1, 1, 2, 3, 4, 5); await flushPromises();
    expect(scrolled()).toEqual([['1', { behavior: 'smooth', block: 'start' }]]);
    running(1, 6); await flushPromises();
    expect(scrolled().map(([id]) => id)).toEqual(['1', '2']);

    const follow = wrapper.get('.follow input');
    expect(follow.attributes('type')).toBe('checkbox');
    expect(wrapper.get('.follow').text()).toBe('Follow the running step');
    (follow.element as HTMLInputElement).focus();
    await follow.setValue(false);
    scroll.mockClear();
    running(1, 7, 8); await flushPromises();
    expect(scroll).not.toHaveBeenCalled();

    await follow.setValue(true); await flushPromises();
    expect(scrolled()).toEqual([['4', { behavior: 'smooth', block: 'start' }]]);
    expect(document.activeElement).toBe(follow.element);
    running(1, 9); await flushPromises();
    expect(scrolled().map(([id]) => id)).toEqual(['4', '5']);
    wrapper.unmount();
  });

  it('brings a running step of a short deployment into view without animation under reduced motion', async () => {
    const { wrapper, scroll, scrolled } = await open('/deployments/1', true);
    running(1, 1, 2); await flushPromises();
    expect(scroll).not.toHaveBeenCalled();
    const follow = wrapper.get('.follow input');
    await follow.setValue(false);
    await follow.setValue(true); await flushPromises();
    expect(scrolled()).toEqual([['2', { behavior: 'auto', block: 'nearest' }]]);

    // Between steps nothing runs: resuming leaves the page where it is.
    const steps = useSteps();
    for (const id of [1, 2]) steps.addStep({ ...steps.steps[id], state: 'success', finished: new Date(Date.UTC(2026, 11, 1, 10, 1, id)) });
    scroll.mockClear();
    await follow.setValue(false);
    await follow.setValue(true); await flushPromises();
    expect(scroll).not.toHaveBeenCalled();
    running(1, 3);
    await follow.setValue(false);
    await follow.setValue(true); await flushPromises();
    expect(scrolled()).toEqual([['3', { behavior: 'auto', block: 'nearest' }]]);
    wrapper.unmount();
  });

  it('follows again after switching deployments and ignores progress of the former one', async () => {
    const { page, wrapper, scroll, scrolled } = await open('/deployments/1');
    running(1, 1, 2, 3, 4, 5);
    running(2, 11, 12, 13, 14, 15);
    await flushPromises();
    await wrapper.get('.follow input').setValue(false);
    scroll.mockClear();

    await page.router.push('/deployments/2'); await flushPromises();
    expect((wrapper.get('.follow input').element as HTMLInputElement).checked).toBe(true);
    expect(scrolled()).toEqual([['11', { behavior: 'smooth', block: 'start' }]]);
    running(1, 6); await flushPromises();
    expect(scrolled().map(([id]) => id)).toEqual(['11']);

    useDeployments().deployments[2].finished = new Date('2026-12-01T10:05:00Z'); await flushPromises();
    expect(wrapper.find('.follow').exists()).toBe(false);
    running(2, 16); await flushPromises();
    expect(scrolled().map(([id]) => id)).toEqual(['11']);
    wrapper.unmount();
  });
});

it.each([[false, true], [true, false], [null, false]])('offers a service token by the administrator flag %s', async (isAdmin, refused) => {
  const page = await setup(ServiceDetail, '/services/1');
  const store = useServices();
  store.services[1] = { id: 1, name: 'fixture', data: {} };
  useAuth().isAdmin = isAdmin;
  const wrapper = page.mount();
  await flushPromises();
  expect(wrapper.get('button[type="submit"]').attributes('disabled') !== undefined).toBe(refused);
  expect(wrapper.find('.admin-hint').exists()).toBe(refused);
  wrapper.unmount();
});
