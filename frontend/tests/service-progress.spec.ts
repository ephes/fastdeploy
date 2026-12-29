import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { nextTick } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';
import { describe, expect, it, vi } from 'vitest';
import { formatDateTime, formatRelative } from '../src/format';
import ProgressCount from '../src/components/ProgressCount.vue';
import ServiceList from '../src/components/ServiceList.vue';
import { routes } from '../src/routes';
import { useDeployments } from '../src/stores/deployment';
import { useServices } from '../src/stores/service';
import { useSteps } from '../src/stores/step';
import type { Deployment } from '../src/typings';

function deployment(id: number, serviceId: number, finished: Date | null): Deployment {
  return { id, serviceId, finished, started: new Date('2026-01-01T11:00:00Z'), type: 'deployment', user: 'fixture', origin: 'fixture' };
}

function setup() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return {
    store: useDeployments(),
    mountProgress: (id: number) => mount(ProgressCount, {
      props: { service: { id, name: 'fixture', data: {} } },
      global: { plugins: [pinia], stubs: { RouterLink: { template: '<a><slot /></a>' } } },
    }),
  };
}

it('indexes retained deployments once for all service cards on each update', async () => {
  const { store, mountProgress } = setup();
  let visits = 0;
  for (let id = 1; id <= 500; id++) {
    const serviceId = Math.ceil(id / 10);
    store.deployments[id] = {
      ...deployment(id, serviceId, new Date('2026-01-01T12:00:00Z')),
      get serviceId() { visits++; return serviceId; },
    };
  }
  store.deployments[501] = deployment(501, 1, null);
  const cards = Array.from({ length: 50 }, (_, index) => mountProgress(index + 1));
  try {
    expect(cards[0].text()).toContain('Watch live');
    expect(cards[0].find('.last').exists()).toBe(false);
    expect(cards[1].get('.last').text()).toContain('#20');
    expect(visits).toBe(500);
    visits = 0;
    store.deployments[501].finished = new Date('2026-01-01T13:00:00Z');
    await nextTick();
    expect(cards[0].get('.last').text()).toContain('#501');
    expect(cards[1].get('.last').text()).toContain('#20');
    expect(visits).toBe(500);
  } finally {
    cards.forEach(card => card.unmount());
  }
});

it('links to the latest completion across out-of-order finishes and breaks time ties by id', async () => {
  const { store, mountProgress } = setup();
  const card = mountProgress(1);
  const early = new Date('2026-01-01T12:00:00Z');
  const late = new Date('2026-01-01T13:00:00Z');
  store.deployments[9] = deployment(9, 1, null);
  store.deployments[10] = deployment(10, 1, early);
  store.deployments[11] = deployment(11, 2, late);
  await nextTick();
  store.deployments[9].finished = late;
  await nextTick();
  try {
    expect(card.get('.last a').text()).toBe('#9');
    expect(card.get('.last span').attributes('title')).toBe(formatDateTime(late));
    expect(card.get('.last span').text()).toBe(formatRelative(late, Date.now()));
    store.deployments[10].finished = late;
    await nextTick();
    expect(card.get('.last a').text()).toBe('#10');
    expect(card.get('.last span').attributes('title')).toBe(formatDateTime(late));
  } finally {
    card.unmount();
  }
});

describe('the Services page right after login', () => {
  const run = (id: number, service_id: number, finished: string | null) =>
    ({ id, service_id, finished, started: '2026-01-01T11:00:00Z', user: 'fixture', origin: 'fixture' });
  const step = (id: number, state: string) => ({
    id, deployment_id: 5, name: `step-${id}`, state, message: '',
    started: state === 'pending' ? null : '2026-01-01T11:00:00Z', finished: state === 'success' ? '2026-01-01T11:00:01Z' : null,
  });

  async function openServices(
    history: () => Promise<unknown>,
    stepPage: () => Promise<unknown> = async () => [step(3, 'pending'), step(2, 'running'), step(1, 'success')],
    inventoryComplete: Record<number, boolean> = {},
  ) {
    const pinia = createPinia();
    setActivePinia(pinia);
    useServices().services = { 1: { id: 1, name: 'busy', data: {} }, 2: { id: 2, name: 'idle', data: {} } };
    const steps = vi.fn(stepPage);
    useDeployments().client = { get: history } as any;
    useSteps().client = { get: steps } as any;
    useSteps().inventoryComplete = inventoryComplete;
    const router = createRouter({ history: createMemoryHistory(), routes });
    await router.push('/');
    const wrapper = mount(ServiceList, { global: { plugins: [pinia, router] } });
    await flushPromises();
    const activity = (name: string) => wrapper.findAll('.list-service')
      .find(row => row.get('.name').text() === name)!.get('.activity').text().replace(/\s+/g, ' ');
    return { wrapper, activity, steps };
  }

  it('shows a deployment that already runs, counted against all its steps, and the last finished one', async () => {
    const { wrapper, activity, steps } = await openServices(async () => [run(5, 1, null), run(4, 2, '2026-01-01T12:00:00Z')]);
    expect(activity('busy')).toContain('Running');
    expect(activity('busy')).toContain('1 of 3 steps');
    expect(activity('busy')).toContain('Watch live');
    expect(activity('idle')).toContain('Last deployment #4');
    // finished runs show no count, so only the running one needs its steps
    expect(steps).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it('says so when the deployments cannot be loaded and completes the row on retry', async () => {
    const history = vi.fn().mockRejectedValueOnce(new Error('private')).mockResolvedValue([run(5, 1, null)]);
    const { wrapper, activity } = await openServices(history);
    expect(wrapper.get('.history-error').text()).toContain('Could not load deployment history');
    await wrapper.get('.history-error button').trigger('click');
    await flushPromises();
    expect(wrapper.find('.history-error').exists()).toBe(false);
    expect(activity('busy')).toContain('1 of 3 steps');
    wrapper.unmount();
  });

  it('claims no step count and asks only once when the steps cannot be loaded', async () => {
    const { wrapper, activity, steps } = await openServices(async () => [run(5, 1, null)], async () => { throw new Error('private'); });
    expect(activity('busy')).toContain('Running');
    // a live event delivers one step of an unknown number
    useSteps().onMessage({ type: 'step', id: 2, deploymentId: 5, name: 'step-2', state: 'success', finished: new Date() } as any);
    await flushPromises();
    expect(activity('busy')).not.toContain('steps');
    expect(steps).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it('loads the steps itself when the deployment page was left before it had them', async () => {
    const { wrapper, activity } = await openServices(async () => [run(5, 1, null)], async () => [step(1, 'success')], { 5: false });
    expect(activity('busy')).toContain('1 of 1 steps');
    wrapper.unmount();
  });
});
