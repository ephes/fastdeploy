import { vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { initPinia } from './conftest';
import { useDeployments } from '../src/stores/deployment';
import { useSteps } from '../src/stores/step';
import { deploymentPage } from '../src/restAdmission';
import { deploymentResult, resultBadge } from '../src/deploymentResult';
import DeploymentList from '../src/components/DeploymentList.vue';

vi.mock('vue-router', () => ({ useRoute: () => ({ query: {} }) }));

const FINISHED = '2026-11-01T00:05:00Z';
const row = (id: number, finished: string | null, result?: string) => ({
  id, service_id: 1, started: '2026-11-01T00:00:00Z', finished, origin: 'fixture', user: 'fixture-user',
  type: 'deployment', ...(result === undefined ? {} : { result }),
});
const event = (id: number, finished: string | null) => ({
  type: 'deployment' as const, id, serviceId: 1, origin: 'fixture', user: 'fixture-user',
  started: new Date('2026-11-01T00:00:00Z'), finished: finished === null ? null : new Date(finished),
});

beforeEach(() => initPinia());

function badges(wrapper: ReturnType<typeof mount>) {
  return Object.fromEntries(wrapper.findAll('tbody tr').map(tr => [
    tr.get('.id').text(), [tr.get('.badge').text(), tr.get('.badge').classes().filter(name => name !== 'badge')],
  ]));
}

it('shows the reported result of every history row', async () => {
  const store = useDeployments();
  store.client = { get: vi.fn().mockResolvedValue([
    row(6, null, 'running'), row(5, null, 'failed'), row(4, FINISHED, 'failed'),
    row(3, FINISHED, 'succeeded'), row(2, FINISHED, 'incomplete'), row(1, FINISHED),
  ]) } as any;
  const wrapper = mount(DeploymentList, { global: { stubs: { 'router-link': true } } });
  await flushPromises();
  expect(wrapper.findAll('th').map(th => th.text())).toContain('Result');
  expect(badges(wrapper)).toEqual({
    '#6': ['Running', ['running']],
    '#5': ['Failed', ['failure']],
    '#4': ['Failed', ['failure']],
    '#3': ['Succeeded', ['success']],
    '#2': ['Incomplete', ['incomplete']],
    // A row without a reported result (an older server) never shows a guessed success.
    '#1': ['Finished', ['finished']],
  });
  wrapper.unmount();
});

it('shows "Finished" after a finish event and the reported result once the row is reloaded', async () => {
  const store = useDeployments();
  let respond!: (rows: unknown[]) => void;
  const get = vi.fn()
    .mockResolvedValueOnce([row(7, null, 'running')])
    .mockImplementationOnce(() => new Promise(resolve => { respond = resolve; }));
  store.client = { get } as any;
  const wrapper = mount(DeploymentList, { global: { stubs: { 'router-link': true } } });
  await flushPromises();
  expect(badges(wrapper)['#7']).toEqual(['Running', ['running']]);

  store.onMessage(event(7, FINISHED));
  await flushPromises();
  expect(get).toHaveBeenLastCalledWith('deployments/?limit=1&before_id=8');
  expect(badges(wrapper)['#7']).toEqual(['Finished', ['finished']]);

  respond([row(7, FINISHED, 'failed')]);
  await flushPromises();
  expect(badges(wrapper)['#7']).toEqual(['Failed', ['failure']]);
  wrapper.unmount();
});

it('keeps "Finished" when reloading a finished row fails, and reloads only history rows', async () => {
  const store = useDeployments();
  const get = vi.fn().mockResolvedValueOnce([row(7, null, 'running')]).mockRejectedValueOnce(new Error('fixture failure'));
  store.client = { get } as any;
  const wrapper = mount(DeploymentList, { global: { stubs: { 'router-link': true } } });
  await flushPromises();
  store.onMessage(event(7, FINISHED));
  await flushPromises();
  expect(get).toHaveBeenCalledTimes(2);
  expect(badges(wrapper)['#7']).toEqual(['Finished', ['finished']]);
  // A start event is no reason to reload.
  store.onMessage(event(8, null));
  await flushPromises();
  expect(get).toHaveBeenCalledTimes(2);
  expect(badges(wrapper)['#8']).toEqual(['Running', ['running']]);
  wrapper.unmount();
});

it('shows Failed in the list as soon as a live step event reports a failure, like the deployment page', async () => {
  const store = useDeployments();
  store.client = { get: vi.fn().mockResolvedValue([row(9, null, 'running')]) } as any;
  const wrapper = mount(DeploymentList, { global: { stubs: { 'router-link': true } } });
  await flushPromises();
  useSteps().onMessage({ type: 'step', id: 1, deploymentId: 9, name: 'build', state: 'failure', message: '',
    started: null, finished: null } as any);
  await flushPromises();
  expect(badges(wrapper)['#9']).toEqual(['Failed', ['failure']]);
  wrapper.unmount();
});

it('takes the result of a page row whose finish an event delivered first', async () => {
  const store = useDeployments();
  let respond!: (rows: unknown[]) => void;
  store.client = { get: () => new Promise(resolve => { respond = resolve; }) } as any;
  const wrapper = mount(DeploymentList, { global: { stubs: { 'router-link': true } } });
  // For example the history request itself finished an orphan and published the finish.
  store.onMessage(event(4, FINISHED));
  respond([row(4, FINISHED, 'failed')]);
  await flushPromises();
  expect(badges(wrapper)['#4']).toEqual(['Failed', ['failure']]);
  wrapper.unmount();
});

it('keeps the known result when a finish event repeats, also during the reload', async () => {
  const store = useDeployments();
  let respond!: (rows: unknown[]) => void;
  const get = vi.fn()
    .mockResolvedValueOnce([row(5, FINISHED, 'succeeded'), row(4, null, 'running')])
    .mockImplementationOnce(() => new Promise(resolve => { respond = resolve; }));
  store.client = { get } as any;
  const wrapper = mount(DeploymentList, { global: { stubs: { 'router-link': true } } });
  await flushPromises();
  store.onMessage(event(5, FINISHED));
  await flushPromises();
  expect(badges(wrapper)['#5']).toEqual(['Succeeded', ['success']]);

  store.onMessage(event(4, FINISHED));
  store.onMessage(event(4, FINISHED));
  respond([row(4, FINISHED, 'succeeded')]);
  await flushPromises();
  expect(get).toHaveBeenCalledTimes(2);
  expect(badges(wrapper)['#4']).toEqual(['Succeeded', ['success']]);
  wrapper.unmount();
});

it('keeps a reported failure across a delayed start event and a finish whose reload fails', async () => {
  const store = useDeployments();
  const get = vi.fn().mockResolvedValueOnce([row(6, null, 'failed')]).mockRejectedValueOnce(new Error('fixture failure'));
  store.client = { get } as any;
  const wrapper = mount(DeploymentList, { global: { stubs: { 'router-link': true } } });
  await flushPromises();
  store.onMessage(event(6, null));
  await flushPromises();
  expect(badges(wrapper)['#6']).toEqual(['Failed', ['failure']]);
  store.onMessage(event(6, FINISHED));
  await flushPromises();
  expect(get).toHaveBeenCalledTimes(2);
  expect(badges(wrapper)['#6']).toEqual(['Failed', ['failure']]);
  wrapper.unmount();
});

it.each(['page first', 'row first'])('keeps Failed when an older running REST snapshot arrives later (%s)', async (order) => {
  const store = useDeployments();
  const answers: Record<string, (rows: unknown[]) => void> = {};
  store.client = { get: (url: string) => new Promise(resolve => {
    answers[url.includes('limit=1&') ? 'row' : 'page'] = resolve;
  }) } as any;
  const page = store.fetchDeployments();
  const single = store.fetchDeployment(3);
  const [first, second] = order === 'page first' ? ['page', 'row'] : ['row', 'page'];
  answers[first]([row(3, null, 'failed')]);
  await flushPromises();
  answers[second]([row(3, null, 'running')]);
  await Promise.all([page, single]);
  expect(store.deployments[3].result).toBe('failed');
});

it.each([
  [false, undefined, [], false, 'running'],
  [false, 'running', [{ state: 'success' }, { state: 'running' }], false, 'running'],
  [false, undefined, [{ state: 'failure' }], false, 'failed'],
  [false, 'failed', [], false, 'failed'],
  [true, undefined, [{ state: 'success' }], false, null],
  [true, 'running', [], false, null],
  [true, 'succeeded', [], false, 'succeeded'],
  [true, undefined, [{ state: 'success' }, { state: 'success' }], true, 'succeeded'],
  [true, undefined, [], true, 'incomplete'],
  [true, undefined, [{ state: 'success' }, { state: 'pending' }], true, 'incomplete'],
  [true, 'succeeded', [{ state: 'failure' }], false, 'failed'],
] as const)('applies the backend rule: finished=%s result=%s steps=%j complete=%s -> %s',
  (finished, result, steps, complete, expected) => {
    expect(deploymentResult(finished, result, steps, complete)).toBe(expected);
  });

it('labels an unknown result of a finished deployment as "Finished"', () => {
  expect(resultBadge(null)).toEqual({ name: 'finished', label: 'Finished' });
});

it.each([
  [null, 'succeeded'], [null, 'incomplete'], [FINISHED, 'running'], [FINISHED, 'unknown'], [FINISHED, null],
])('refuses a history page whose row result does not fit (finished=%s, result=%s)', (finished, result) => {
  expect(() => deploymentPage([row(1, finished, result as string)])).toThrow('Invalid REST snapshot');
});

it('admits a history page with and without results', () => {
  expect(deploymentPage([row(2, null, 'failed'), row(1, FINISHED)]).map(d => d.result)).toEqual(['failed', undefined]);
});
