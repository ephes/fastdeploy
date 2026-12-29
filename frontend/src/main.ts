import { createApp } from "vue";
import { createRouter, createWebHistory } from "vue-router";
import App from "./App.vue";
import { Environment } from "./typings";
import {
  useSettings,
  WEBSOCKET_URL_DEFAULT,
  API_BASE_DEFAULT,
} from "./stores/config";
import { useServices } from "./stores/service";
import { useAuth } from "./stores/auth";
import { useDeployments } from "./stores/deployment";
import { useSteps } from "./stores/step";
import { createPinia } from "pinia";
import { routes } from './routes';
import { requireLogin } from './navigation';

const env: Environment = {
  MODE: import.meta.env.MODE || "development",
  PROD: import.meta.env.PROD,
  VITE_API_BASE_PROD: import.meta.env.VITE_API_BASE_PROD?.trim() ?? "",
  VITE_WEBSOCKET_URL_PROD: import.meta.env.VITE_WEBSOCKET_URL_PROD?.trim() ?? "",
  VITE_API_BASE_DEV: import.meta.env.VITE_API_BASE_DEV || API_BASE_DEFAULT,
  VITE_WEBSOCKET_URL_DEV: import.meta.env.VITE_WEBSOCKET_URL_DEV || WEBSOCKET_URL_DEFAULT,
};
// A build without endpoints uses the server it was loaded from: FastDeploy serves the
// interface and the API from one origin.
if (env.PROD && !env.VITE_API_BASE_PROD && !env.VITE_WEBSOCKET_URL_PROD) {
  env.VITE_API_BASE_PROD = window.location.origin;
  env.VITE_WEBSOCKET_URL_PROD = `${window.location.origin.replace(/^http/, "ws")}/deployments/ws`;
}

function isEndpoint(value: string, protocols: readonly string[]): boolean {
  // Both clients append a path to the configured base URL.
  if (!/^[a-z]+:\/\/[^/\\]/i.test(value) || /[?#]/.test(value)) return false;
  try {
    const url = new URL(value);
    return !!url.hostname && protocols.includes(url.protocol) && !url.username && !url.password;
  } catch {
    return false;
  }
}

if (env.PROD) {
  const protocols = {
    VITE_API_BASE_PROD: ["http:", "https:"],
    VITE_WEBSOCKET_URL_PROD: ["ws:", "wss:"],
  } as const;
  const keys = Object.keys(protocols) as (keyof typeof protocols)[];
  const missing = keys.filter(key => !env[key]);
  if (missing.length) {
    throw new Error(`Missing frontend production configuration: ${missing.join(", ")}`);
  }
  const invalid = keys.filter(key => !isEndpoint(env[key], protocols[key]));
  if (invalid.length) {
    throw new Error(`Invalid frontend production configuration: ${invalid.join(", ")}`);
  }
}

// Production builds run below /static/ (see `vite build --base` in package.json),
// so reloads and bookmarks of /static/deployments/5 reach the backend's fallback
// to index.html; the development server runs at /.
const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
});

router.beforeEach((to) => requireLogin(to, useAuth().isAuthenticated));

const app = createApp(App);
const pinia = createPinia();

import "pinia";

declare module "pinia" {
  export interface PiniaCustomProperties {
    env: Environment;
  }
}

pinia.use(({ store }) => {
  store.env = env;
});

app.use(router);
app.use(pinia);

// activate HMR for stores
const stores = [
  useAuth(),
  useSteps(),
  useServices(),
  useSettings(),
  useDeployments(),
];
for (const store of stores) {
  store.useHMRUpdate(import.meta);
}

app.mount("#app");
