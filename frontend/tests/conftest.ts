import { createApp } from "vue";
import { setActivePinia, createPinia } from "pinia";
import { useDeployments } from "../src/stores/deployment";
import { useServices } from "../src/stores/service";
import { useSteps } from "../src/stores/step";
import type { WebsocketClient } from "../src/typings";

export function createEvent(data: any): MessageEvent {
  return { data: JSON.stringify(data) } as MessageEvent;
}

export function initPinia() {
  const app = createApp({});
  const pinia = createPinia();
  app.use(pinia);
  setActivePinia(pinia);
}

/** The Services page loads the newest deployments and the steps of running ones; keep that off the network. */
export function stubActivity() {
  useDeployments().client = { get: async () => [] } as any;
  useSteps().client = { get: async () => [] } as any;
}

/** Authenticate for tests about later events: the refresh this starts stays unanswered. */
export function authenticate(client: WebsocketClient) {
  const stores = [useServices(), useDeployments(), useSteps()];
  const httpClients = stores.map(store => store.client);
  for (const store of stores) store.client = { get: () => new Promise(() => {}) } as any;
  client.onAuthenticationMessage({ type: "authentication", status: "success" });
  stores.forEach((store, index) => { store.client = httpClients[index]; });
}
