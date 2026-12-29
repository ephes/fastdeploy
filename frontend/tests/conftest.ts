import { createApp } from "vue";
import { setActivePinia, createPinia } from "pinia";
import { useDeployments } from "../src/stores/deployment";
import { useSteps } from "../src/stores/step";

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
