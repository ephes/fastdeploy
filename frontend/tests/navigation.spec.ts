import { vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createMemoryHistory, createRouter, createWebHistory } from 'vue-router';
import App from '../src/App.vue';
import Login from '../src/components/Login.vue';
import { routes } from '../src/routes';
import { afterLoginTarget, internalRedirect, loginLocation, requireLogin } from '../src/navigation';
import { SESSION_EXPIRED_MESSAGE, useAuth } from '../src/stores/auth';

const Page = (name: string) => ({ template: `<p>${name}</p>` });

function makeRouter() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: Page('Home') },
      { path: '/services/:id', name: 'service-detail', component: Page('Service') },
      { path: '/deployments', name: 'deployment-list', component: Page('History') },
      { path: '/deployments/:id', name: 'deployment-detail', component: Page('Deployment') },
      { path: '/login', name: 'login', component: Login },
    ],
  });
  router.beforeEach(to => requireLogin(to, useAuth().isAuthenticated));
  return router;
}

afterEach(() => {
  window.history.replaceState(null, '', '/');
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('internalRedirect', () => {
  it.each(['/', '/deployments/7', '/services/1?tab=history#top', '/deployments?service=2'])(
    'accepts the internal path %s', path => {
      expect(internalRedirect(path)).toBe(path);
    });

  it.each([
    ['protocol-relative', '//evil.example/x'],
    ['absolute URL', 'https://evil.example/'],
    ['javascript URL', 'javascript:alert(1)'],
    ['backslash host', '/\\evil.example'],
    ['backslash anywhere', '/services\\1'],
    ['relative path', 'deployments'],
    ['empty', ''],
    ['control character', '/\t/evil.example'],
    ['newline', '/services/1\n'],
    ['login page', '/login'],
    ['login page with query', '/login?redirect=/'],
    ['overlong', '/' + 'a'.repeat(2048)],
  ])('refuses %s', (_label, value) => {
    expect(internalRedirect(value)).toBe(null);
  });

  it.each([undefined, null, 42, ['/deployments'], { path: '/' }])('refuses the non-string %j', value => {
    expect(internalRedirect(value)).toBe(null);
  });
});

describe('loginLocation and requireLogin', () => {
  it('remembers internal pages but not the start page or external targets', () => {
    expect(loginLocation('/deployments/7')).toStrictEqual({ name: 'login', query: { redirect: '/deployments/7' } });
    expect(loginLocation('/')).toStrictEqual({ name: 'login' });
    expect(loginLocation('//evil.example')).toStrictEqual({ name: 'login' });
    expect(loginLocation(null)).toStrictEqual({ name: 'login' });
  });

  it('sends a signed-out visitor to the login page with the requested page', async () => {
    setActivePinia(createPinia());
    const router = makeRouter();
    await router.push('/deployments/7?tab=steps');
    expect(router.currentRoute.value.name).toBe('login');
    expect(router.currentRoute.value.query).toStrictEqual({ redirect: '/deployments/7?tab=steps' });
  });

  it('keeps no return target for an unmatched location', async () => {
    setActivePinia(createPinia());
    const router = makeRouter();
    await router.push('/no-such-page');
    expect(router.currentRoute.value.fullPath).toBe('/login');
  });

  it('leads bookmarks of the former entry document to the start page', async () => {
    setActivePinia(createPinia());
    const router = createRouter({ history: createMemoryHistory(), routes });
    router.beforeEach(to => requireLogin(to, useAuth().isAuthenticated));
    await router.push('/index.html');
    expect(router.currentRoute.value.fullPath).toBe('/login');
    useAuth().accessToken = 'synthetic-token';
    await router.push('/index.html');
    expect(router.currentRoute.value.fullPath).toBe('/');
  });

  it('runs the web history below the build base', async () => {
    setActivePinia(createPinia());
    useAuth().accessToken = 'synthetic-token';
    window.history.replaceState(null, '', '/static/deployments/5?tab=steps');
    const history = createWebHistory('/static/');
    expect(history.location).toBe('/deployments/5?tab=steps');
    const router = createRouter({ history, routes });
    router.beforeEach(to => requireLogin(to, useAuth().isAuthenticated));
    await router.push(history.location);
    expect(router.currentRoute.value.name).toBe('deployment-detail');
    expect(router.currentRoute.value.params).toStrictEqual({ id: '5' });
    expect(router.resolve({ name: 'deployment-list', query: { serviceId: '7' } }).href)
      .toBe('/static/deployments?serviceId=7');
  });

  it('lets a signed-in user through', async () => {
    setActivePinia(createPinia());
    useAuth().accessToken = 'synthetic-token';
    const router = makeRouter();
    await router.push('/deployments/7');
    expect(router.currentRoute.value.fullPath).toBe('/deployments/7');
  });
});

describe('afterLoginTarget', () => {
  it('returns to known internal pages only', () => {
    setActivePinia(createPinia());
    const router = makeRouter();
    expect(afterLoginTarget(router, '/deployments/7')).toBe('/deployments/7');
    expect(afterLoginTarget(router, '/services/1?x=1')).toBe('/services/1?x=1');
    expect(afterLoginTarget(router, '/no-such-page')).toBe('/');
    expect(afterLoginTarget(router, 'https://evil.example/')).toBe('/');
    expect(afterLoginTarget(router, '//evil.example')).toBe('/');
    expect(afterLoginTarget(router, ['/deployments/7'])).toBe('/');
    expect(afterLoginTarget(router, undefined)).toBe('/');
  });
});

describe('Login page', () => {
  async function loginPage(path: string) {
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = makeRouter();
    await router.push(path);
    await router.isReady();
    const auth = useAuth();
    vi.spyOn(auth, 'login').mockImplementation(async () => { auth.accessToken = 'synthetic-token'; });
    const wrapper = mount(Login, { global: { plugins: [pinia, router] } });
    return { router, auth, wrapper };
  }

  it('shows the expiry notice and returns to the previous page after login', async () => {
    const { router, auth, wrapper } = await loginPage('/deployments/7');
    expect(router.currentRoute.value.query.redirect).toBe('/deployments/7');
    auth.errorMessage = SESSION_EXPIRED_MESSAGE;
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toBe(SESSION_EXPIRED_MESSAGE);

    await wrapper.get('form').trigger('submit');
    await flushPromises();

    expect(router.currentRoute.value.fullPath).toBe('/deployments/7');
    expect(auth.errorMessage).toBe(null);
    wrapper.unmount();
  });

  it.each(['https://evil.example/', '//evil.example/', '/\\evil.example', '/unknown'])(
    'ignores the redirect %s', async redirect => {
      const { router, wrapper } = await loginPage(`/login?redirect=${encodeURIComponent(redirect)}`);
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(router.currentRoute.value.fullPath).toBe('/');
      wrapper.unmount();
    });
});

describe('Session expiry with the real router', () => {
  it('returns to the page that was open when the session expired', async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = makeRouter();
    const auth = useAuth();
    auth.accessToken = 'synthetic-token';
    await router.push('/deployments/7?tab=steps');
    await router.isReady();
    // App.vue hands the router to the store, as in the running app
    const wrapper = mount(App, { global: { plugins: [pinia, router] } });

    auth.logout({ expired: true });
    await flushPromises();

    expect(router.currentRoute.value.name).toBe('login');
    expect(router.currentRoute.value.query).toStrictEqual({ redirect: '/deployments/7?tab=steps' });
    expect(wrapper.get('[role="alert"]').text()).toBe(SESSION_EXPIRED_MESSAGE);

    vi.spyOn(auth, 'login').mockImplementation(async () => { auth.accessToken = 'synthetic-token'; });
    await wrapper.get('form').trigger('submit');
    await flushPromises();
    expect(router.currentRoute.value.fullPath).toBe('/deployments/7?tab=steps');
    wrapper.unmount();
  });
});

describe('Logout button', () => {
  it('appears only while signed in and ends the session', async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = makeRouter();
    const auth = useAuth();
    auth.accessToken = 'synthetic-token';
    await router.push('/deployments');
    await router.isReady();
    const dispose = vi.fn();
    auth.websocketClient = { dispose } as any;
    const wrapper = mount(App, { global: { plugins: [pinia, router] } });

    const button = wrapper.get('button.logout');
    expect(button.text()).toBe('Log out');
    await button.trigger('click');
    await flushPromises();

    expect(auth.isAuthenticated).toBe(false);
    expect(dispose).toHaveBeenCalledOnce();
    expect(auth.websocketClient).toBe(null);
    expect(auth.errorMessage).toBe(null);
    expect(router.currentRoute.value.fullPath).toBe('/login');
    expect(wrapper.find('button.logout').exists()).toBe(false);
    wrapper.unmount();
  });
});
