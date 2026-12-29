import { vi } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import { createRouter, createMemoryHistory } from 'vue-router';
import { createPinia, setActivePinia } from 'pinia';
import { routes } from '../src/routes';
import ServiceList from '../src/components/ServiceList.vue';
import DeploymentList from '../src/components/DeploymentList.vue';
import { useServices } from '../src/stores/service';
import { useDeployments } from '../src/stores/deployment';
import { stubActivity } from './conftest';

it('roundtrips a real service-history link through a fresh router and resets paging on back/forward', async () => {
  const pinia = createPinia(); setActivePinia(pinia);
  const router = createRouter({ history: createMemoryHistory(), routes });
  await router.push('/'); await router.isReady();
  useServices().services[7] = { id: 7, name: 'fixture-seven', data: {} };
  stubActivity();
  const services = mount(ServiceList, { global: { plugins: [pinia, router], stubs: { ProgressCount: true } } });
  const href = services.get('a[href="/deployments?serviceId=7"]').attributes('href')!;
  services.unmount();
  const fresh = createRouter({ history: createMemoryHistory(), routes });
  expect(fresh.resolve(href).name).toBe('deployment-list');
  expect(fresh.resolve(href).query.serviceId).toBe('7');
  await fresh.push(href); await fresh.isReady();
  const store = useDeployments();
  let resolveOld!: (rows: any[]) => void;
  const get = vi.fn().mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }))
    .mockResolvedValue([{ id: 202, service_id: 8, started: '2026-11-01T00:00:00Z', finished: null, user: 'synthetic', origin: 'fixture-eight' }]);
  store.client = { get } as any;
  const list = mount(DeploymentList, { global: { plugins: [pinia, fresh] } });
  expect(get).toHaveBeenLastCalledWith('deployments/?limit=50&service_id=7');
  store.historyBeforeId = 50; // a prior paging cursor must not survive a filter change
  await fresh.push('/deployments?serviceId=8'); await flushPromises();
  expect(get).toHaveBeenLastCalledWith('deployments/?limit=50&service_id=8');
  resolveOld([{ id: 101, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'synthetic', origin: 'obsolete-seven' }]); await flushPromises();
  expect(list.text()).toContain('fixture-eight');
  expect(list.text()).not.toContain('obsolete-seven');
  get.mockResolvedValueOnce([{ id: 103, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'synthetic', origin: 'fixture-seven' }]);
  fresh.back();
  await vi.waitFor(() => expect(get).toHaveBeenLastCalledWith('deployments/?limit=50&service_id=7'));
  await flushPromises();
  expect(list.text()).toContain('fixture-seven');
  expect(list.text()).not.toContain('fixture-eight');
  fresh.forward();
  await vi.waitFor(() => expect(get).toHaveBeenLastCalledWith('deployments/?limit=50&service_id=8'));
  await flushPromises();
  expect(list.text()).toContain('fixture-eight');
  expect(list.text()).not.toContain('fixture-seven');
  list.unmount();
});

it.each(['serviceId=abc', 'serviceId=7&serviceId=7', 'serviceId', 'serviceId=', 'serviceId=0', 'serviceId=2147483648', 'serviceId=9007199254740992'])(
  'rejects a bookmarked filter %s until the all-services link is followed', async query => {
    const pinia = createPinia();
    const store = useDeployments(pinia);
    const get = vi.fn().mockResolvedValue([]);
    store.client = { get } as any;
    const router = createRouter({ history: createMemoryHistory(), routes });
    await router.push('/deployments?' + query);
    const list = mount(DeploymentList, { global: { plugins: [pinia, router] } });
    expect(list.get('[role="alert"]').text()).toContain('Invalid service filter');
    expect(list.find('table').exists()).toBe(false);
    expect(list.find('button').exists()).toBe(false);
    await store.restoreHistory(() => true);
    expect(get).not.toHaveBeenCalled();

    await list.get('a').trigger('click');
    await flushPromises();
    expect(router.currentRoute.value.fullPath).toBe('/deployments');
    expect(get.mock.calls).toEqual([['deployments/?limit=50']]);
    list.unmount();
  },
);

it('discards an outstanding page and its cursor across back/forward to an invalid filter', async () => {
  const pinia = createPinia();
  const store = useDeployments(pinia);
  const rows = Array.from({ length: 50 }, (_, index) => ({
    id: 100 - index, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'fixture', origin: 'first-page',
  }));
  let finishPage!: (rows: unknown[]) => void;
  const get = vi.fn().mockResolvedValueOnce(rows)
    .mockImplementationOnce(() => new Promise(resolve => { finishPage = resolve; }))
    .mockResolvedValue([]);
  store.client = { get } as any;
  const router = createRouter({ history: createMemoryHistory(), routes });
  await router.push('/deployments?serviceId=7');
  const list = mount(DeploymentList, { global: { plugins: [pinia, router] } });
  await flushPromises();
  expect(list.text()).toContain('first-page');
  await list.get('button').trigger('click');
  expect(get).toHaveBeenLastCalledWith('deployments/?limit=50&service_id=7&before_id=51');

  await router.push('/deployments?serviceId=7&serviceId=8');
  finishPage([{ ...rows[0], id: 50, origin: 'late-page' }]);
  await flushPromises();
  expect(store.historyBeforeId).toBeNull();
  expect(store.historyIds).toEqual([]);
  expect(store.deployments[50]).toBeUndefined();
  expect(list.find('table').exists()).toBe(false);
  expect(list.find('button').exists()).toBe(false);
  expect(get).toHaveBeenCalledTimes(2);

  router.back();
  await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(3));
  expect(get).toHaveBeenLastCalledWith('deployments/?limit=50&service_id=7');
  router.forward();
  await vi.waitFor(() => expect(list.get('[role="alert"]').text()).toContain('Invalid service filter'));
  expect(get).toHaveBeenCalledTimes(3);
  list.unmount();
});

it.each(['already running', 'while invalid', 'via another service'])(
  'recovers shared deployments after invalid history (reconnect %s)', async scenario => {
    const pinia = createPinia();
    const store = useDeployments(pinia);
    const row = { id: 5, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'fixture', origin: 'fixture' };
    const finishedRows = [{ ...row, finished: '2026-11-01T00:00:05Z' }];
    const get = vi.fn().mockResolvedValueOnce([row]);
    let finishRefresh!: (rows: unknown[]) => void;
    if (scenario === 'already running') {
      get.mockImplementationOnce(() => new Promise(resolve => { finishRefresh = resolve; }));
    }
    if (scenario === 'via another service') get.mockResolvedValueOnce([]);
    get.mockResolvedValueOnce(finishedRows);
    store.client = { get } as any;
    const router = createRouter({ history: createMemoryHistory(), routes });
    await router.push('/deployments?serviceId=7');
    const list = mount(DeploymentList, { global: { plugins: [pinia, router] } });
    await flushPromises();
    const expected = [['deployments/?limit=50&service_id=7']];
    const pending = scenario === 'already running' ? store.restoreHistory(() => true) : null;
    await router.push('/deployments?serviceId=abc');
    if (pending) {
      finishRefresh(finishedRows);
      await pending;
      expected.push(['deployments/?limit=50&service_id=7']);
    } else {
      await store.restoreHistory(() => true);
    }
    expect(get.mock.calls).toEqual(expected);
    if (scenario === 'via another service') {
      await router.push('/deployments?serviceId=8');
      await flushPromises();
      expected.push(['deployments/?limit=50&service_id=8']);
    }
    expect(store.deployments[5].finished).toBeNull();
    list.unmount();
    await flushPromises();
    expect(get.mock.calls).toEqual([...expected, ['deployments/?limit=50']]);
    expect(store.deployments[5].finished).toBeInstanceOf(Date);
  },
);

it('recovers the interrupted global depth after a socket replacement and a filtered detour', async () => {
  const pinia = createPinia();
  const store = useDeployments(pinia);
  const rows = Array.from({ length: 51 }, (_, index) => ({
    id: 100 - index, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'fixture', origin: 'fixture',
  }));
  const first = rows.slice(0, 50);
  let finishOld!: (rows: unknown[]) => void;
  let finishFiltered!: (rows: unknown[]) => void;
  const get = vi.fn().mockResolvedValueOnce(first).mockResolvedValueOnce(rows.slice(50))
    .mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve; }))
    .mockImplementationOnce(() => new Promise(resolve => { finishFiltered = resolve; }))
    .mockResolvedValueOnce(first)
    .mockResolvedValueOnce([{ ...rows[50], finished: '2026-11-01T00:01:00Z' }]);
  store.client = { get } as any;
  const router = createRouter({ history: createMemoryHistory(), routes });
  await router.push('/deployments');
  const list = mount(DeploymentList, { global: { plugins: [pinia, router] } });
  await flushPromises();
  await list.get('button').trigger('click');
  await flushPromises();
  let connected = true;
  const refresh = store.restoreHistory(() => connected);
  await router.push('/deployments?serviceId=abc');
  await router.push('/deployments?serviceId=8');
  connected = false;
  list.unmount();
  finishFiltered([{ ...rows[0], id: 8, service_id: 8 }]);
  finishOld([]);
  await refresh;
  await flushPromises();
  expect(store.deployments[8]).toBeUndefined();
  expect(store.deployments[50]?.finished).toBeNull();
  expect(store.historyBeforeId).toBeNull();
  expect(get).toHaveBeenCalledTimes(4);
  await store.restoreHistory(() => true);
  expect(get.mock.calls.slice(4)).toEqual([['deployments/?limit=50'], ['deployments/?limit=50&before_id=51']]);
  expect(store.deployments[50].finished).toBeInstanceOf(Date);
});

it('recovers shared deployments after a reconnect during a valid service filter', async () => {
  const pinia = createPinia();
  const store = useDeployments(pinia);
  const seven = { id: 5, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'fixture', origin: 'fixture-seven' };
  const eight = { ...seven, id: 6, service_id: 8, origin: 'fixture-eight' };
  const get = vi.fn().mockResolvedValueOnce([eight, seven]).mockResolvedValueOnce([eight]).mockResolvedValueOnce([eight])
    .mockResolvedValueOnce([eight, { ...seven, finished: '2026-11-01T00:00:05Z' }]);
  store.client = { get } as any;
  const router = createRouter({ history: createMemoryHistory(), routes });
  await router.push('/deployments');
  const list = mount(DeploymentList, { global: { plugins: [pinia, router] } });
  await flushPromises();
  await router.push('/deployments?serviceId=8'); await flushPromises();
  await store.restoreHistory(() => true);
  expect(get.mock.calls.slice(1)).toEqual([['deployments/?limit=50&service_id=8'], ['deployments/?limit=50&service_id=8']]);
  expect(store.deployments[5].finished).toBeNull();
  list.unmount();
  await flushPromises();
  expect(get).toHaveBeenLastCalledWith('deployments/?limit=50');
  expect(store.deployments[5].finished).toBeInstanceOf(Date);
});

it('hides the rows and cursor of a service filter while all services load or fail', async () => {
  const pinia = createPinia();
  const store = useDeployments(pinia);
  const rows = Array.from({ length: 50 }, (_, index) => ({
    id: 100 - index, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'fixture', origin: 'service-seven',
  }));
  let failGlobal!: (error: Error) => void;
  const get = vi.fn().mockResolvedValueOnce(rows)
    .mockImplementationOnce(() => new Promise((_, reject) => { failGlobal = reject; }));
  store.client = { get } as any;
  const router = createRouter({ history: createMemoryHistory(), routes });
  await router.push('/deployments?serviceId=7');
  const list = mount(DeploymentList, { global: { plugins: [pinia, router] } });
  await flushPromises();
  expect(store.historyBeforeId).toBe(51);
  await list.get('a').trigger('click');
  await flushPromises();
  expect(get).toHaveBeenLastCalledWith('deployments/?limit=50');
  expect(list.text()).not.toContain('service-seven');
  expect(store.historyBeforeId).toBeNull();
  expect(list.findAll('button').map(button => button.text())).toEqual([]);
  failGlobal(new Error('offline'));
  await flushPromises();
  expect(list.text()).not.toContain('service-seven');
  expect(list.text()).toContain('Could not load deployment history');
  expect(list.get('button').text()).toBe('Retry history');
  list.unmount();
});

describe('deferred global recovery', () => {
  const row = (id: number, serviceId = 7, finished: string | null = null) => ({
    id, service_id: serviceId, started: '2026-11-01T00:00:00Z', finished, user: 'fixture', origin: 'fixture',
  });
  const twoPages = Array.from({ length: 51 }, (_, index) => row(100 - index));
  const finishedTail = [{ ...twoPages[50], finished: '2026-11-01T00:01:00Z' }];

  async function openGlobalTwoPages(get: ReturnType<typeof vi.fn>) {
    const pinia = createPinia();
    const store = useDeployments(pinia);
    store.client = { get } as any;
    const router = createRouter({ history: createMemoryHistory(), routes });
    await router.push('/deployments');
    const list = mount(DeploymentList, { global: { plugins: [pinia, router] } });
    await flushPromises();
    await list.get('button').trigger('click');
    await flushPromises();
    return { store, router, list };
  }

  it('restores the earlier global depth after a reconnect under a filter', async () => {
    const get = vi.fn().mockResolvedValueOnce(twoPages.slice(0, 50)).mockResolvedValueOnce(twoPages.slice(50))
      .mockResolvedValueOnce([row(6, 8)]).mockResolvedValueOnce([row(6, 8)])
      .mockResolvedValueOnce(twoPages.slice(0, 50)).mockResolvedValueOnce(finishedTail);
    const { store, router, list } = await openGlobalTwoPages(get);
    await router.push('/deployments?serviceId=8'); await flushPromises();
    await store.restoreHistory(() => true);
    list.unmount(); await flushPromises();
    expect(get.mock.calls.slice(4)).toEqual([['deployments/?limit=50'], ['deployments/?limit=50&before_id=51']]);
    expect(store.deployments[50].finished).toBeInstanceOf(Date);
  });

  it('returns to the global window on leaving a filter so a later reconnect refreshes it', async () => {
    const get = vi.fn().mockResolvedValueOnce(twoPages.slice(0, 50)).mockResolvedValueOnce(twoPages.slice(50))
      .mockResolvedValueOnce([row(6, 8)])
      .mockResolvedValueOnce(twoPages.slice(0, 50)).mockResolvedValueOnce(finishedTail);
    const { store, router, list } = await openGlobalTwoPages(get);
    await router.push('/deployments?serviceId=8'); await flushPromises();
    list.unmount(); await flushPromises();
    expect(get).toHaveBeenCalledTimes(3);
    expect(store.historyServiceId).toBeUndefined();
    await store.restoreHistory(() => true);
    expect(get.mock.calls.slice(3)).toEqual([['deployments/?limit=50'], ['deployments/?limit=50&before_id=51']]);
    expect(store.deployments[50].finished).toBeInstanceOf(Date);
    expect(store.historyRecovery).toBeNull();
  });

  it('keeps a global reconnect refresh pending when a filter retires it', async () => {
    let finishGlobal!: (rows: unknown[]) => void;
    const get = vi.fn().mockResolvedValueOnce(twoPages.slice(0, 50)).mockResolvedValueOnce(twoPages.slice(50))
      .mockImplementationOnce(() => new Promise(resolve => { finishGlobal = resolve; }))
      .mockResolvedValueOnce([row(6, 8)])
      .mockResolvedValueOnce(twoPages.slice(0, 50)).mockResolvedValueOnce(finishedTail);
    const { store, router, list } = await openGlobalTwoPages(get);
    const refresh = store.restoreHistory(() => true);
    await router.push('/deployments?serviceId=8'); await flushPromises();
    finishGlobal(twoPages.slice(0, 50));
    await refresh;
    expect(store.deployments[50].finished).toBeNull();
    list.unmount(); await flushPromises();
    expect(get.mock.calls.slice(4)).toEqual([['deployments/?limit=50'], ['deployments/?limit=50&before_id=51']]);
    expect(store.deployments[50].finished).toBeInstanceOf(Date);
  });
});

it('keeps the saved global depth when all services open before the replacement socket recovers', async () => {
  const pinia = createPinia();
  const store = useDeployments(pinia);
  const rows = Array.from({ length: 51 }, (_, index) => ({
    id: 100 - index, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'fixture', origin: 'fixture',
  }));
  const get = vi.fn().mockResolvedValueOnce(rows.slice(0, 50)).mockResolvedValueOnce(rows.slice(50))
    .mockResolvedValueOnce([]).mockResolvedValueOnce([]).mockResolvedValueOnce(rows.slice(0, 50))
    .mockResolvedValueOnce(rows.slice(0, 50)).mockResolvedValueOnce([{ ...rows[50], finished: '2026-11-01T00:01:00Z' }]);
  store.client = { get } as any;
  const router = createRouter({ history: createMemoryHistory(), routes });
  await router.push('/deployments');
  const list = mount(DeploymentList, { global: { plugins: [pinia, router] } });
  await flushPromises();
  await list.get('button').trigger('click');
  await flushPromises();
  let connected = true;
  await router.push('/deployments?serviceId=8'); await flushPromises();
  await store.restoreHistory(() => connected);
  connected = false; // the socket is replaced before the global recovery runs
  await router.push('/deployments'); await flushPromises();
  await store.restoreHistory(() => true);
  expect(get.mock.calls.slice(4)).toEqual([['deployments/?limit=50'], ['deployments/?limit=50'], ['deployments/?limit=50&before_id=51']]);
  expect(store.deployments[50].finished).toBeInstanceOf(Date);
  list.unmount();
});

it('pages past 200 runs with the selected service and drops the older window on filter change', async () => {
  const pinia = createPinia();
  const store = useDeployments(pinia);
  const rows = Array.from({ length: 251 }, (_, i) => ({
    id: 251 - i, service_id: 7, started: '2026-11-01T00:00:00Z', finished: null, user: 'fixture', origin: 'fixture',
  }));
  const get = vi.fn(async (url: string) => {
    const params = new URL(url, 'https://fixture.test').searchParams;
    if (params.get('service_id') !== '7') return [];
    return rows.filter(r => r.id < Number(params.get('before_id') ?? Infinity)).slice(0, 50);
  });
  store.client = { get } as any;
  const router = createRouter({ history: createMemoryHistory(), routes });
  await router.push('/deployments?serviceId=7');
  const list = mount(DeploymentList, { attachTo: document.body, global: { plugins: [pinia, router] } });
  const click = async (label: string) => {
    const button = list.findAll('button').find(button => button.text() === label)!;
    button.element.focus();
    await button.trigger('click');
    await flushPromises();
  };
  try {
    await flushPromises();
    for (let i = 0; i < 3; i++) await click('Load more');
    expect(list.findAll('tbody tr')).toHaveLength(200);
    await click('Older runs');
    expect(document.activeElement).toBe(list.get('h1').element);
    expect(get).toHaveBeenLastCalledWith('deployments/?limit=50&service_id=7&before_id=52');
    await click('Load more');
    expect(list.findAll('tbody tr')).toHaveLength(51);
    expect(list.find('a[aria-label="details for 1"]').exists()).toBe(true);
    await click('Latest runs');
    expect(document.activeElement).toBe(list.get('h1').element);
    expect(list.find('a[aria-label="details for 251"]').exists()).toBe(true);
    for (let i = 0; i < 3; i++) await click('Load more');
    let finish!: (page: typeof rows) => void;
    get.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    await click('Older runs');
    await router.push('/deployments?serviceId=8');
    finish(rows.slice(200, 250));
    await flushPromises();
    expect(store.historyIds).toEqual([]);
    expect(store.historyWindowBeforeId).toBeNull();
    expect(get).toHaveBeenLastCalledWith('deployments/?limit=50&service_id=8');
  } finally {
    list.unmount();
  }
});
