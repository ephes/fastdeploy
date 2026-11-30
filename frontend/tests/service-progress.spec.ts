import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { nextTick } from 'vue';
import { expect, it } from 'vitest';
import { formatDateTime, formatRelative } from '../src/format';
import ProgressCount from '../src/components/ProgressCount.vue';
import { useDeployments } from '../src/stores/deployment';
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
