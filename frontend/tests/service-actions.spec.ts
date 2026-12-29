import type { ServiceWithId } from '../src/typings';
import { vi } from 'vitest';
import { mount, flushPromises, RouterLinkStub } from '@vue/test-utils';
import { createEvent, initPinia, stubActivity } from './conftest';
import ServiceList from '../src/components/ServiceList.vue';
import { useServices } from '../src/stores/service';
import { useDeployments } from '../src/stores/deployment';
import { useAuth } from '../src/stores/auth';
import { createWebsocketClient } from '../src/websocket';
import { MAX_RESPONSE_BYTES } from '../src/stores/httpClient';

const originalConfirm = window.confirm;
const { push } = vi.hoisted(() => ({ push: vi.fn() }));
vi.mock('vue-router', () => ({ useRouter: () => ({ push, currentRoute: { value: null } }) }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function action(wrapper: any, kind: 'Deploy' | 'Delete', name: string) {
  const row = wrapper.findAll('tr.list-service').find((candidate: any) => candidate.find('td').text() === name)!;
  return row.findAll('button')[kind === 'Deploy' ? 0 : 1];
}
function setup() {
  const store = useServices();
  store.services = { 1: { id: 1, name: 'first', data: {} }, 2: { id: 2, name: 'second', data: {} } };
  const wrapper = mount(ServiceList, { global: { stubs: { 'router-link': RouterLinkStub, ProgressCount: true } } });
  return { store, wrapper };
}

beforeEach(() => { initPinia(); stubActivity(); push.mockReset(); });
afterEach(() => { window.confirm = originalConfirm; vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it('matches the name filter case-insensitively, including context-dependent letters', async () => {
  const { store, wrapper } = setup();
  store.services = { ...store.services, 3: { id: 3, name: 'ΟΣ-api', data: {} } };
  await flushPromises();
  const filter = wrapper.get('input[type="search"]');
  for (const query of ['σ', 'Σ', 'ος', 'SeCoNd']) {
    await filter.setValue(query);
    const expected = query === 'SeCoNd' ? ['second'] : ['ΟΣ-api'];
    expect(wrapper.findAll('.list-service .name').map(cell => cell.text())).toEqual(expected);
  }
  wrapper.unmount();
});

it('keeps pending actions and their feedback on the filtered service across a reset', async () => {
  const { store, wrapper } = setup();
  const token = deferred<string | null>();
  const issue = vi.spyOn(store, 'fetchServiceToken').mockReturnValue(token.promise);
  const remove = vi.spyOn(store, 'deleteService').mockResolvedValue(false);
  window.confirm = vi.fn().mockReturnValue(true);
  const filter = wrapper.get('input[type="search"]');
  const status = wrapper.get('.service-filter [role="status"]');
  await filter.setValue('EcO');
  expect(wrapper.findAll('.list-service .name').map(cell => cell.text())).toEqual(['second']);
  expect(status.text()).toContain('1 of 2');
  await action(wrapper, 'Delete', 'second').trigger('click');
  expect(remove).toHaveBeenCalledExactlyOnceWith(2);
  await action(wrapper, 'Deploy', 'second').trigger('click');
  expect(issue).toHaveBeenCalledWith('second', 'frontend', 1, expect.any(Function));

  await filter.setValue('first');
  expect(status.text()).toContain('action status for 1 hidden service');
  expect(action(wrapper, 'Deploy', 'first').attributes('disabled')).toBeUndefined();
  await wrapper.get('.service-filter button').trigger('click');
  expect(action(wrapper, 'Deploy', 'second').attributes('disabled')).toBeDefined();
  await filter.setValue('missing');
  expect(status.text()).toContain('No matching services.');
  expect(wrapper.findAll('.list-service')).toHaveLength(0);
  token.resolve(null);
  await flushPromises();
  expect(status.text()).toContain('action status for 1 hidden service');

  await wrapper.get('.service-filter button').trigger('click');
  expect(status.text()).toBe('2 of 2 services');
  expect(wrapper.findAll('.list-service .name').map(cell => cell.text())).toEqual(['first', 'second']);
  expect(wrapper.get('.list-service [role="alert"]').text()).toContain('second');
  store.services = {};
  await flushPromises();
  expect(status.text()).toBe('No services yet.');
  wrapper.unmount();
});

it('confirms the named service/history, cancels without a request, and deletes only after success', async () => {
  const { store, wrapper } = setup();
  const response = deferred<any>();
  const remove = vi.fn().mockReturnValue(response.promise);
  store.client = { delete: remove } as any;
  const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValue(true);
  window.confirm = confirm;
  const button = action(wrapper, 'Delete', 'first');
  await button.trigger('click');
  expect(remove).not.toHaveBeenCalled();
  expect(confirm.mock.calls[0][0]).toContain('first');
  expect(confirm.mock.calls[0][0]).toContain('history');
  await button.trigger('click'); await button.trigger('click');
  expect(remove).toHaveBeenCalledTimes(1);
  expect(store.services[1]).toBeDefined();
  expect(button.attributes('disabled')).toBeDefined();
  response.resolve({ detail: 'Service 1 deleted' }); await flushPromises();
  expect(store.services[1]).toBeUndefined();
  expect(store.services[2].name).toBe('second');
  expect(action(wrapper, 'Delete', 'second').attributes('aria-label')).toBe('Delete second');
  wrapper.unmount();
});

it('shares the pending deletion with remounted lists and direct callers', async () => {
  const { store, wrapper } = setup();
  const response = deferred<unknown>();
  const remove = vi.fn().mockReturnValue(response.promise);
  store.client = { delete: remove } as any;
  window.confirm = vi.fn().mockReturnValue(true);

  await action(wrapper, 'Delete', 'first').trigger('click');
  wrapper.unmount();
  const remounted = mount(ServiceList, { global: { stubs: { 'router-link': true, ProgressCount: true } } });
  const button = action(remounted, 'Delete', 'first');
  await button.trigger('click');
  const duplicate = store.deleteService(1);
  expect(remove).toHaveBeenCalledTimes(1);
  await expect(duplicate).resolves.toBe(false);
  expect(button.attributes('disabled')).toBeDefined();

  response.reject({ response: { status: 409 } });
  await flushPromises();
  expect(store.pendingDeletes.has(1)).toBe(false);
  expect(button.attributes('disabled')).toBeUndefined();
  expect(remounted.get('[role="alert"]').text()).toContain('running');
  remounted.unmount();
});

it.each([409, 404, 403, 0])('keeps deletion refusal/transport failure visible and retryable (%s)', async status => {
  const { store, wrapper } = setup();
  window.confirm = vi.fn().mockReturnValue(true);
  const remove = vi.fn().mockRejectedValueOnce({ response: { status }, message: 'synthetic-secret', body: { detail: 'synthetic-secret' } }).mockResolvedValueOnce({ detail: 'deleted' });
  store.client = { delete: remove } as any;
  const button = action(wrapper, 'Delete', 'first');
  await button.trigger('click'); await flushPromises();
  expect(store.services[1]).toBeDefined();
  const feedback = { 409: 'running', 404: 'no longer exists', 403: 'Deleting a service requires an administrator.' }[status as 409 | 404 | 403];
  expect(wrapper.get('[role="alert"]').text()).toContain(feedback ?? 'Could not confirm');
  expect(wrapper.text()).not.toContain('synthetic-secret');
  expect(button.attributes('disabled')).toBeUndefined();
  await button.trigger('click'); await flushPromises();
  expect(store.services[1]).toBeUndefined();
  wrapper.unmount();
});

it.each([
  [409, 'deployment is running'],
  [404, 'no longer exists'],
  [200, 'Could not confirm deletion'],
])('shows deletion feedback for HTTP %i with an oversized body', async (status, feedback) => {
  const { store, wrapper } = setup();
  window.confirm = vi.fn().mockReturnValue(true);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('x'.repeat(MAX_RESPONSE_BYTES + 1), { status })));

  await action(wrapper, 'Delete', 'first').trigger('click');
  await flushPromises();

  expect(store.services[1]).toBeDefined();
  expect(wrapper.get('[role="alert"]').text()).toContain(feedback);
  wrapper.unmount();
});

it('does not offer force confirmation for a sync refusal with an oversized body', async () => {
  const store = useServices();
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('x'.repeat(MAX_RESPONSE_BYTES + 1), { status: 409 })));

  await expect(store.syncServices()).resolves.toEqual({ synced: false });

  expect(store.syncRefusal).toBeNull();
  expect(store.syncReceipt).toBeNull();
  expect(store.syncErrorMessage).toBe('Services sync failed');
});

it('bounds a pending launch per service and navigates only after confirmed success', async () => {
  const { store, wrapper } = setup();
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('synthetic-credential');
  const response = deferred<Response>();
  const fetch = vi.fn().mockReturnValue(response.promise);
  vi.stubGlobal('fetch', fetch);
  const button = action(wrapper, 'Deploy', 'first');
  await button.trigger('click'); await button.trigger('click'); await flushPromises();
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(button.attributes('disabled')).toBeDefined();
  expect(action(wrapper, 'Deploy', 'second').attributes('disabled')).toBeUndefined();
  expect(push).not.toHaveBeenCalled();
  response.resolve(new Response(JSON.stringify({ id: 7, service_id: 1, started: '2026-11-01T00:00:00Z', finished: null, origin: 'fixture', user: 'fixture' }), { headers: { 'Content-Type': 'application/json' } }));
  await flushPromises();
  expect(push).toHaveBeenCalledWith({ name: 'deployment-detail', params: { id: 7 } });
  wrapper.unmount();
});

it('asks for a new selection when a service is replaced during token issuance', async () => {
  const { store, wrapper } = setup();
  const credential = { token_type: 'bearer', service_token: 'synthetic-token' };
  const token = deferred<typeof credential>();
  store.client.post = vi.fn().mockReturnValueOnce(token.promise).mockResolvedValueOnce(credential);
  const fetch = vi.fn().mockImplementation(async () => new Response(JSON.stringify({
    id: 7, service_id: 3, origin: 'frontend', user: 'synthetic',
    started: '2026-11-01T00:00:00Z', finished: null,
  })));
  vi.stubGlobal('fetch', fetch);
  const websocket = createWebsocketClient();
  websocket.registerStore(store);
  websocket.onAuthenticationMessage({ type: 'authentication', status: 'success' });

  await action(wrapper, 'Deploy', 'first').trigger('click');
  expect(store.client.post).toHaveBeenCalledTimes(1);
  websocket.onMessage(createEvent({ ...store.services[1], type: 'service', deleted: true }));
  websocket.onMessage(createEvent({ type: 'service', id: 3, name: 'first', data: {} }));
  token.resolve(credential);
  await flushPromises();

  expect(fetch).not.toHaveBeenCalled();
  expect(push).not.toHaveBeenCalled();
  expect(wrapper.get('[role="alert"]').text()).toContain('Select the service again');
  await action(wrapper, 'Deploy', 'first').trigger('click');
  await flushPromises();
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(push).toHaveBeenCalledExactlyOnceWith({ name: 'deployment-detail', params: { id: 7 } });
  expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  wrapper.unmount();
});

it('ignores a start acknowledgement for a deployment deleted while the POST was pending', async () => {
  const { store, wrapper } = setup();
  const deployments = useDeployments();
  const websocket = createWebsocketClient();
  websocket.registerStore(deployments);
  websocket.onAuthenticationMessage({ type: "authentication", status: "success" });
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('synthetic-credential');
  const deleted = deferred<Response>();
  const unaffected = deferred<Response>();
  const fetch = vi.fn().mockReturnValueOnce(deleted.promise).mockReturnValueOnce(unaffected.promise);
  vi.stubGlobal('fetch', fetch);
  const row = { id: 7, service_id: 1, started: '2026-11-01T00:00:00Z', finished: null, origin: 'fixture', user: 'fixture' };
  const reply = (body: typeof row) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });
  await action(wrapper, 'Deploy', 'first').trigger('click');
  await action(wrapper, 'Deploy', 'second').trigger('click');
  await flushPromises();
  expect(fetch).toHaveBeenCalledTimes(2);

  websocket.onMessage(createEvent({ ...row, type: 'deployment', deleted: true }));
  deleted.resolve(reply(row));
  await flushPromises();
  expect(push).not.toHaveBeenCalled();
  expect(deployments.deployments[7]).toBeUndefined();
  expect(wrapper.get('[role="alert"]').text()).toContain('Check its history');

  unaffected.resolve(reply({ ...row, id: 6, service_id: 2 }));
  await flushPromises();
  expect(deployments.deployments[6].serviceId).toBe(2);
  expect(push).toHaveBeenCalledExactlyOnceWith({ name: 'deployment-detail', params: { id: 6 } });
  wrapper.unmount();
});

it.each(['conflict', 'network', 'token'])('shows safe launch feedback and permits a deliberate retry after %s', async failure => {
  const { store, wrapper } = setup();
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue(failure === 'token' ? null : 'synthetic-credential');
  const fetch = vi.fn().mockImplementation(async () => {
    if (failure === 'network') throw new Error('synthetic-secret');
    return new Response(JSON.stringify({ detail: { message: 'synthetic-secret' } }), { status: 409, headers: { 'Content-Type': 'application/json' } });
  });
  vi.stubGlobal('fetch', fetch);
  const button = action(wrapper, 'Deploy', 'first');
  await button.trigger('click'); await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('first');
  expect(wrapper.text()).not.toContain('synthetic-secret');
  expect(button.attributes('disabled')).toBeUndefined();
  expect(push).not.toHaveBeenCalled();
  expect(fetch).toHaveBeenCalledTimes(failure === 'token' ? 0 : 1);
  wrapper.unmount();
});

it('directs refused starts with an orphan backlog to deployment history', async () => {
  const { store, wrapper } = setup();
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('synthetic-credential');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
    JSON.stringify({ detail: { code: 'orphan_backlog', message: 'synthetic-private-detail' } }),
    { status: 409, headers: { 'Content-Type': 'application/json' } },
  )));

  await action(wrapper, 'Deploy', 'first').trigger('click');
  await flushPromises();

  expect(wrapper.get('[role="alert"]').text()).toContain('Open deployment history to reconcile orphaned deployments');
  const link = wrapper.get('[role="alert"]').getComponent(RouterLinkStub);
  expect(link.props('to')).toEqual({ name: 'deployment-list', query: { serviceId: 1 } });
  expect(wrapper.text()).not.toContain('synthetic-private-detail');
  expect(push).not.toHaveBeenCalled();
  wrapper.unmount();
});

it('names a running deployment only when the refusal says so', async () => {
  const { store, wrapper } = setup();
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('synthetic-credential');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
    JSON.stringify({ detail: { message: 'synthetic-private-detail', deployment_id: 9 } }),
    { status: 409, headers: { 'Content-Type': 'application/json' } },
  )));
  await action(wrapper, 'Deploy', 'first').trigger('click');
  await flushPromises();
  expect(wrapper.get('[role="alert"]').text()).toContain('A deployment is already running for first');
  const link = wrapper.get('[role="alert"]').getComponent(RouterLinkStub);
  expect(link.props('to')).toEqual({ name: 'deployment-detail', params: { id: 9 } });
  expect(link.text()).toContain('#9');
  expect(push).not.toHaveBeenCalled();
  expect(wrapper.text()).not.toContain('synthetic-private-detail');
  wrapper.unmount();
});

it.each([
  {}, { deployment_id: 0 }, { deployment_id: -1 }, { deployment_id: 1.5 },
  { deployment_id: '9' }, { deployment_id: Number.MAX_SAFE_INTEGER + 1 },
  { code: 'unknown', deployment_id: 9 },
])('keeps an unrecognized conflict generic (%j)', async detail => {
  const { wrapper } = setup();
  vi.spyOn(useDeployments(), 'startDeployment').mockRejectedValue({
    response: { status: 409 }, body: { detail: { ...detail, message: 'foreign-message' } },
  });
  await action(wrapper, 'Deploy', 'first').trigger('click');
  await flushPromises();

  const alert = wrapper.get('[role="alert"]');
  expect(alert.text()).toContain('The server refused to start first');
  expect(alert.findComponent(RouterLinkStub).exists()).toBe(false);
  expect(wrapper.html()).not.toContain('foreign-message');
  expect(push).not.toHaveBeenCalled();
  wrapper.unmount();
});

it.each(['retry', 'other launch', 'replace service', 'end session'])('retires the conflict link on %s', async change => {
  const { store, wrapper } = setup();
  const conflict = { response: { status: 409 }, body: { detail: { deployment_id: 9 } } };
  const pending = deferred<null>();
  vi.spyOn(useDeployments(), 'startDeployment').mockRejectedValueOnce(conflict).mockReturnValueOnce(pending.promise);
  await action(wrapper, 'Deploy', 'first').trigger('click');
  await flushPromises();
  const links = () => wrapper.findAll('[role="alert"] a');
  expect(links()).toHaveLength(1);

  if (change === 'replace service') store.services[1] = { id: 1, name: 'replacement', data: {} };
  else if (change === 'end session') {
    useAuth().endSession();
    store.services[1] = { id: 1, name: 'first', data: {} };
  }
  else await action(wrapper, 'Deploy', change === 'retry' ? 'first' : 'second').trigger('click');
  await flushPromises();
  expect(links()).toHaveLength(0);
  wrapper.unmount();
  pending.resolve(null);
  await flushPromises();
});

it('discards a late conflict when the selected service disappears and its ID is reused', async () => {
  const { store, wrapper } = setup();
  const pending = deferred<never>();
  vi.spyOn(useDeployments(), 'startDeployment').mockReturnValueOnce(pending.promise);
  await action(wrapper, 'Deploy', 'first').trigger('click');
  store.onMessage({ type: 'service', id: 1, deleted: true } as ServiceWithId);
  store.services[1] = { id: 1, name: 'replacement', data: {} };
  pending.reject({ response: { status: 409 }, body: { detail: { deployment_id: 9 } } });
  await flushPromises();
  expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  expect(push).not.toHaveBeenCalled();
  wrapper.unmount();
});

it('gives generic refusal feedback when an oversized 409 body is discarded', async () => {
  const { store, wrapper } = setup();
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('synthetic-credential');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
    JSON.stringify({ detail: { code: 'orphan_backlog' } }),
    { status: 409, headers: { 'Content-Type': 'application/json', 'Content-Length': String(64 * 1024 * 1024) } },
  )));
  await action(wrapper, 'Deploy', 'first').trigger('click');
  await flushPromises();
  const alert = wrapper.get('[role="alert"]').text();
  expect(alert).toContain('The server refused to start first');
  expect(alert).not.toContain('already running');
  expect(alert).not.toContain('orphaned');
  expect(push).not.toHaveBeenCalled();
  wrapper.unmount();
});

it('ignores a late launch success after logout even when supplied by a store mock', async () => {
  const { wrapper } = setup();
  const response = deferred<any>();
  vi.spyOn(useDeployments(), 'startDeployment').mockReturnValue(response.promise);
  await action(wrapper, 'Deploy', 'first').trigger('click');
  useAuth().endSession();
  response.resolve({ id: 7 }); await flushPromises();
  expect(push).not.toHaveBeenCalled();
  wrapper.unmount();
});


it('puts fixed token-issuance feedback in one contextual row alert', async () => {
  const { store, wrapper } = setup();
  store.client = { post: vi.fn().mockRejectedValue({ response: { status: 403 }, body: { detail: 'Service token issuance requires an administrator' } }) } as any;
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch);
  await action(wrapper, 'Deploy', 'first').trigger('click'); await flushPromises();
  expect(store.client.post).toHaveBeenCalledTimes(1);
  expect(fetch).not.toHaveBeenCalled();
  expect(wrapper.findAll('[role="alert"]')).toHaveLength(1);
  expect(wrapper.get('[role="alert"]').text()).toContain('first');
  expect(wrapper.get('[role="alert"]').text()).toContain('requires an administrator');
  expect(store.serviceTokenErrorMessage).toBe('');
  wrapper.unmount();
});

it('clears a deletion error when a deletion event confirms removal', () => {
  const { store, wrapper } = setup();
  store.deleteErrors[1] = 'synthetic-error';
  store.onMessage({ type: 'service', id: 1, deleted: true } as any);
  expect(store.services[1]).toBeUndefined();
  expect(store.deleteErrors[1]).toBeUndefined();
  wrapper.unmount();
});

it.each([{ service_id: 2 }, { id: 0 }, { started: 'invalid' }, { finished: false }])('never navigates after invalid successful launch response: %j', async invalid => {
  const { store, wrapper } = setup();
  vi.spyOn(store, 'fetchServiceToken').mockResolvedValue('synthetic-token');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
    id: 7, service_id: 1, origin: 'frontend', user: 'synthetic',
    started: '2026-11-01T00:00:00Z', finished: null, ...invalid,
  }))));
  await action(wrapper, 'Deploy', 'first').trigger('click'); await flushPromises();
  expect(push).not.toHaveBeenCalled();
  expect(useDeployments().deployments).toEqual({});
  expect(wrapper.get('[role="alert"]').text()).toContain('history before retrying');
  wrapper.unmount();
});

it.each(['success', 'transport loss', 'HTTP conflict'])('settles a socket-confirmed deletion without affecting a replacement (%s)', async outcome => {
  const store = useServices();
  store.services[1] = { id: 1, name: 'first', data: {} };
  const response = deferred<unknown>();
  store.client.delete = vi.fn().mockReturnValue(response.promise);
  const websocket = createWebsocketClient();
  websocket.registerStore(store);
  websocket.onAuthenticationMessage({ type: 'authentication', status: 'success' });
  const first = store.deleteService(1);
  websocket.onMessage(createEvent({ ...store.services[1], type: 'service', deleted: true }));
  expect(store.services[1]).toBeUndefined();
  websocket.onMessage(createEvent({ type: 'service', id: 1, name: 'replacement', data: {} } as ServiceWithId));
  await expect(store.deleteService(1)).resolves.toBe(false);
  expect(store.client.delete).toHaveBeenCalledTimes(1);

  if (outcome === 'success') response.resolve(null);
  else if (outcome === 'transport loss') response.reject(new TypeError('Connection lost'));
  else response.reject({ response: { status: 409 } });
  await expect(first).resolves.toBe(outcome !== 'HTTP conflict');
  expect(store.services[1].name).toBe('replacement');
  expect(store.deleteErrors[1]).toBeUndefined();
  expect(store.pendingDeletes.has(1)).toBe(false);
});

it('settles a socket-confirmed deletion when HTTP returns 404 and a stale inventory is pending', async () => {
  const store = useServices();
  const service = { id: 1, name: 'first', data: {} };
  store.services[1] = service;
  const response = deferred<unknown>();
  const inventory = deferred<typeof service[]>();
  store.client.delete = vi.fn().mockReturnValue(response.promise);
  store.client.get = vi.fn().mockReturnValue(inventory.promise);
  const websocket = createWebsocketClient();
  websocket.registerStore(store);
  websocket.onAuthenticationMessage({ type: 'authentication', status: 'success' });

  const deleting = store.deleteService(1);
  const refreshing = store.fetchServices();
  websocket.onMessage(createEvent({ ...service, type: 'service', deleted: true }));
  expect(store.services[1]).toBeUndefined();
  response.reject({ response: { status: 404 } });
  await expect(deleting).resolves.toBe(true);
  expect(store.pendingDeletes.has(1)).toBe(false);
  expect(store.deleteErrors[1]).toBeUndefined();

  inventory.resolve([service]);
  await refreshing;
  expect(store.services[1]).toBeUndefined();
  expect(store.servicesError).toBe('');
});

it('keeps a transport failure unconfirmed when the socket deleted a different service', async () => {
  const { store, wrapper } = setup();
  const response = deferred<unknown>();
  store.client.delete = vi.fn().mockReturnValue(response.promise);
  const pending = store.deleteService(1);
  store.onMessage({ type: 'service', id: 2, deleted: true } as ServiceWithId);

  response.reject(new TypeError('Connection lost'));
  await expect(pending).resolves.toBe(false);
  expect(store.services[2]).toBeUndefined();
  expect(store.services[1].name).toBe('first');
  expect(store.deleteErrors[1]).toContain('Could not confirm deletion');
  wrapper.unmount();
});

it('ignores a socket-confirmed deletion from a retired session when its HTTP response is lost', async () => {
  const store = useServices();
  const auth = useAuth();
  const row = { id: 1, name: 'first', data: {} };
  store.services[1] = row;
  const old = deferred<unknown>();
  store.client.delete = vi.fn().mockReturnValue(old.promise);
  const retiring = store.deleteService(1);
  store.onMessage({ type: 'service', id: 1, deleted: true } as ServiceWithId);
  auth.logout();

  store.services[1] = row;
  const current = deferred<unknown>();
  store.client.delete = vi.fn().mockReturnValue(current.promise);
  const pending = store.deleteService(1);
  old.reject(new TypeError('Connection lost'));
  await expect(retiring).resolves.toBe(false);
  expect(store.pendingDeletes.has(1)).toBe(true);
  expect(store.services[1]).toEqual(row);
  expect(store.deleteErrors[1]).toBeUndefined();

  current.reject(new TypeError('Connection lost'));
  await expect(pending).resolves.toBe(false);
  expect(store.deleteErrors[1]).toContain('Could not confirm deletion');
});

it('keeps a confirmed deletion out of a pending snapshot', async () => {
  const store = useServices();
  const row = { id: 1, name: 'first', data: {} };
  store.services[1] = row;
  const snapshot = deferred<unknown>();
  const old = deferred<unknown>();
  store.client.get = vi.fn().mockReturnValue(snapshot.promise);
  store.client.delete = vi.fn().mockReturnValue(old.promise);
  const refresh = store.fetchServices();
  const first = store.deleteService(1);
  old.resolve(null);
  await expect(first).resolves.toBe(true);
  expect(store.deleteErrors[1]).toBeUndefined();
  snapshot.resolve([row]);
  await refresh;
  expect(store.services[1]).toBeUndefined();
});

function adminButtons(wrapper: any) {
  const sync = wrapper.findAll('button').find((button: any) => button.text() === 'sync')!;
  return [action(wrapper, 'Deploy', 'first'), action(wrapper, 'Delete', 'first'), sync];
}

it('disables the admin buttons with a hint for users the server reports as non-administrators', async () => {
  const { store, wrapper } = setup();
  store.serviceNames = ['first', 'second', 'third'];
  const auth = useAuth();
  auth.isAdmin = false;
  await flushPromises();
  const remove = vi.fn();
  store.client = { delete: remove, post: vi.fn() } as any;
  window.confirm = vi.fn().mockReturnValue(true);

  for (const button of adminButtons(wrapper)) {
    expect(button.attributes('disabled')).toBeDefined();
    await button.trigger('click');
  }
  expect(remove).not.toHaveBeenCalled();
  expect(store.client.post).not.toHaveBeenCalled();
  expect(wrapper.get('.admin-hint').text()).toContain('Only administrators can deploy, sync or delete services');

  // a refused sync offers no retry for non-administrators either
  store.syncRefusal = { message: 'too many', wouldDelete: ['second'], total: 2, confirmation: 'a'.repeat(64) };
  await flushPromises();
  expect(wrapper.get('button.force').attributes('disabled')).toBeDefined();
  store.syncRefusal = { message: 'too many', wouldDelete: [], total: 2, confirmation: 'a'.repeat(64) };
  await flushPromises();
  expect(wrapper.findAll('button').find((button: any) => button.text() === 'retry sync')!.attributes('disabled')).toBeDefined();
  wrapper.unmount();
});

it.each([true, null])('keeps the admin buttons usable when the administrator flag is %s', async isAdmin => {
  const { store, wrapper } = setup();
  store.serviceNames = ['first', 'second', 'third'];
  useAuth().isAdmin = isAdmin;
  await flushPromises();
  for (const button of adminButtons(wrapper)) expect(button.attributes('disabled')).toBeUndefined();
  expect(wrapper.find('.admin-hint').exists()).toBe(false);
  wrapper.unmount();
});

it('names the administrator requirement when a sync is refused with 403', async () => {
  const store = useServices();
  store.client = { post: vi.fn().mockRejectedValue({ response: { status: 403 }, body: { detail: 'synthetic-secret' }, message: 'Forbidden' }) } as any;
  await expect(store.syncServices()).resolves.toEqual({ synced: false });
  expect(store.syncErrorMessage).toBe('Syncing services requires an administrator.');
});

describe('services sync without new service names', () => {
  const syncButton = (wrapper: any) => wrapper.get('.page-head button');
  function refused(wouldDelete: string[]) {
    const error: any = new Error('Conflict');
    error.response = { status: 409 };
    error.body = { detail: { message: 'Refusing to delete synthetic services', would_delete: wouldDelete, total: 2, confirmation: 'b'.repeat(64) } };
    return error;
  }

  it('applies an edited definition of a registered service with an ordinary sync', async () => {
    const { store, wrapper } = setup();
    store.serviceNames = ['first', 'second'];
    const post = vi.fn().mockResolvedValue({ detail: 'Services synced', updated: ['first'], deleted: [], skipped: [] });
    const get = vi.fn().mockResolvedValue([{ id: 1, name: 'first', data: { edited: true } }, { id: 2, name: 'second', data: {} }]);
    store.client = { post, get } as any;
    window.confirm = vi.fn();
    await flushPromises();

    expect(wrapper.text()).not.toContain('Not added yet');
    expect(syncButton(wrapper).text()).toBe('sync');
    expect(syncButton(wrapper).attributes('disabled')).toBeUndefined();
    await syncButton(wrapper).trigger('click');
    await flushPromises();

    expect(post).toHaveBeenCalledExactlyOnceWith('/services/sync', undefined, {});
    expect(window.confirm).not.toHaveBeenCalled();
    expect(wrapper.get('.sync-receipt').text()).toContain('Updated first');
    expect(store.services[1].data).toEqual({ edited: true });
    wrapper.unmount();
  });

  it('shows the deletion proposal first when a definition was removed', async () => {
    const { store, wrapper } = setup();
    store.serviceNames = ['first'];
    const post = vi.fn().mockRejectedValue(refused(['second']));
    store.client = { post, get: vi.fn() } as any;
    window.confirm = vi.fn().mockReturnValue(true);
    await flushPromises();

    await syncButton(wrapper).trigger('click');
    await flushPromises();

    expect(post).toHaveBeenCalledExactlyOnceWith('/services/sync', undefined, {});
    expect(window.confirm).not.toHaveBeenCalled();
    expect(wrapper.get('.sync-refusal').text()).toContain('Services that would be deleted: second');
    expect(wrapper.get('.sync-refusal button.force').attributes('disabled')).toBeUndefined();
    expect(store.services[2].name).toBe('second');
    wrapper.unmount();
  });

  it('starts one request for a double click and keeps the button busy until the list is reloaded', async () => {
    const { store, wrapper } = setup();
    store.serviceNames = ['first', 'second', 'third'];
    const response = deferred<unknown>();
    const refresh = deferred<unknown>();
    const post = vi.fn().mockReturnValue(response.promise);
    store.client = { post, get: vi.fn().mockReturnValue(refresh.promise) } as any;
    await flushPromises();

    // New names stay listed on their own; the one sync action covers them too.
    expect(wrapper.get('.page-head .sub').text()).toBe('Not added yet: third');
    expect(wrapper.findAll('.page-head button')).toHaveLength(1);
    const button = syncButton(wrapper);
    const first = button.trigger('click');
    await button.trigger('click');
    await first;
    expect(post).toHaveBeenCalledTimes(1);
    expect(button.attributes('disabled')).toBeDefined();
    expect(button.text()).toBe('Syncing…');

    response.resolve({ detail: 'Services synced', updated: ['third'], deleted: [], skipped: [] });
    await flushPromises();
    expect(button.attributes('disabled')).toBeDefined();
    refresh.resolve([]);
    await flushPromises();
    expect(button.attributes('disabled')).toBeUndefined();
    expect(button.text()).toBe('sync');
    expect(post).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });
});
