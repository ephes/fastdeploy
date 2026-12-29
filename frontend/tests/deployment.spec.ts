import { vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import ServiceList from "../src/components/ServiceList.vue";
import { initPinia, createEvent, stubActivity } from "./conftest";
import { createWebsocketClient } from "../src/websocket";
import { pythonToJavascript } from "../src/converters";
import { useServices } from "../src/stores/service";
import { useDeployments } from "../src/stores/deployment";
import { getClient } from "../src/stores/httpClient";

const apiDeployment = {
  id: 1,
  service_id: 1,
  origin: "GitHub",
  user: "deploy",
  started: "2021-11-23T10:03:01.000000",
  finished: null,
  type: "deployment",
};

const deployment = pythonToJavascript(apiDeployment);

describe("Deployment Store Websocket", () => {
  beforeEach(() => {
    initPinia();
    useServices().services[1] = { id: 1, name: "fastdeploy", data: {} };
  });

  it("has no deployments store registered", () => {
    const deploymentsStore = useDeployments();
    const websocketClient = createWebsocketClient();
    websocketClient.onMessage(
      createEvent({ ...apiDeployment, type: "deployment" })
    );
    expect(deploymentsStore.deployments).toStrictEqual({});
  });

  it("has a deployments store registered", () => {
    const deploymentsStore = useDeployments();
    const websocketClient = createWebsocketClient();
    websocketClient.registerStore(deploymentsStore);
    websocketClient.onAuthenticationMessage({ type: "authentication", status: "success" });
    websocketClient.onMessage(
      createEvent({ ...apiDeployment, type: "deployment" })
    );
    expect(deploymentsStore.deployments[deployment.id]).toStrictEqual(
      pythonToJavascript(apiDeployment)
    );
  });
});

describe("Deployment Store Actions", () => {
  beforeEach(() => {
    initPinia();
    useServices().services[1] = { id: 1, name: "fastdeploy", data: {} };
  });

  it("starts a deployment", async () => {
    const servicesStore = useServices();
    const deploymentsStore = useDeployments();
    servicesStore.fetchServiceToken = vi.fn().mockResolvedValue("service-token");
    const client = {
      async post<T = unknown>(): Promise<T> {
        return new Promise<any>((resolve, reject) => {
          resolve(apiDeployment);
        });
      },
      options: { headers: {} },
    } as any;
    await deploymentsStore.startDeployment("fastdeploy", client);
    expect(deploymentsStore.deployments[deployment.id]).toStrictEqual(
      deployment
    );
  });

  it("shows a started deployment under its service right away", async () => {
    const servicesStore = useServices();
    const deploymentsStore = useDeployments();
    servicesStore.fetchServiceToken = vi.fn().mockResolvedValue("service-token");
    // what the backend answers: snake case keys, dates as strings
    const startResponse = {
      id: 2,
      service_id: 1,
      origin: "frontend",
      user: "deploy",
      started: "2021-11-23T10:03:01.000000",
      finished: null,
    };
    const client = {
      async post<T = unknown>(): Promise<T> {
        return startResponse as any;
      },
      options: { headers: {} },
    } as any;

    const started = (await deploymentsStore.startDeployment("fastdeploy", client))!;

    expect(started).toStrictEqual(pythonToJavascript(startResponse));
    expect(started.serviceId).toBe(1);
    expect(started.started).toBeInstanceOf(Date);
    expect("service_id" in started).toBe(false);
    expect(Object.keys(deploymentsStore.getDeploymentsByService(1))).toStrictEqual(["2"]);
    expect(Object.keys(deploymentsStore.getActiveDeploymentsByService(1))).toStrictEqual(["2"]);
    expect(deploymentsStore.getDeploymentsByService(2)).toStrictEqual({});
  });

  it("keeps a newer websocket state when the start response arrives late", async () => {
    const servicesStore = useServices();
    const deploymentsStore = useDeployments();
    const websocketClient = createWebsocketClient();
    websocketClient.registerStore(deploymentsStore);
    websocketClient.onAuthenticationMessage({ type: "authentication", status: "success" });
    servicesStore.fetchServiceToken = vi.fn().mockResolvedValue("service-token");
    let respond!: (value: any) => void;
    const client = {
      post: () => new Promise<any>((resolve) => (respond = resolve)),
      options: { headers: {} },
    } as any;
    const starting = deploymentsStore.startDeployment("fastdeploy", client);
    await Promise.resolve();
    await Promise.resolve();

    // the deployment finishes (seen over the websocket) before the
    // response of the request that started it has arrived
    const finishedMessage = {
      id: 2,
      service_id: 1,
      origin: "frontend",
      user: "deploy",
      started: "2021-11-23T10:03:01.000000",
      finished: "2021-11-23T10:03:05.000000",
      type: "deployment",
    };
    websocketClient.onMessage(createEvent(finishedMessage));
    respond({ ...finishedMessage, finished: null });
    const started = (await starting)!;

    expect(deploymentsStore.deployments[2].finished).toBeInstanceOf(Date);
    expect(started.finished).toBeInstanceOf(Date);
    expect(deploymentsStore.getActiveDeploymentsByService(1)).toStrictEqual({});
    expect(Object.keys(deploymentsStore.getDeploymentsByService(1))).toStrictEqual(["2"]);
  });

  it("uses the service token only for the start request on a reused client", async () => {
    const servicesStore = useServices();
    const deploymentsStore = useDeployments();
    servicesStore.fetchServiceToken = vi.fn().mockResolvedValue("synthetic-service-token");
    const client = getClient();
    client.options.headers.Authorization = "Bearer synthetic-user-token";
    const transport = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(new Response(JSON.stringify(apiDeployment)))
      .mockResolvedValueOnce(new Response("[]"));

    try {
      await deploymentsStore.startDeployment("fastdeploy", client);
      await client.get("services/");

      expect(transport.mock.calls.map(([, options]) =>
        new Headers(options?.headers).get("Authorization")
      )).toEqual(["Bearer synthetic-service-token", "Bearer synthetic-user-token"]);
      expect(client.options.headers.Authorization).toBe("Bearer synthetic-user-token");
    } finally {
      transport.mockRestore();
    }
  });

  it("shows the issuance refusal and never starts a run with a missing token", async () => {
    const servicesStore = useServices();
    const deploymentsStore = useDeployments();
    servicesStore.client = {
      post: vi.fn().mockRejectedValue({
        message: "Forbidden",
        response: { status: 403 },
        body: { detail: "Service token issuance requires an administrator" },
      }),
      options: { headers: {} },
    } as any;
    const client = { post: vi.fn(), options: { headers: {} } } as any;
    const started = await deploymentsStore.startDeployment("fastdeploy", client);
    expect(started).toBeNull();
    expect(client.post).not.toHaveBeenCalled();
    expect(client.options.headers.Authorization).toBeUndefined();
    expect(deploymentsStore.deployments).toStrictEqual({});
    stubActivity();
    const wrapper = mount(ServiceList, {
      global: { stubs: { "router-link": true, "progress-count": true } },
    });
    expect(wrapper.find('[role="alert"]').text()).toContain(
      "Service token issuance requires an administrator"
    );
    wrapper.unmount();
  });

  it("fetches the list of deployments", async () => {
    const deploymentsStore = useDeployments();
    deploymentsStore.client = {
      async get<T = unknown>(url: string | number): Promise<T> {
        return new Promise<any>((resolve) => {
          resolve([apiDeployment]);
        });
      },
      options: { headers: {} },
    } as any;
    await deploymentsStore.fetchDeployments();
    expect(deploymentsStore.deployments[deployment.id]).toStrictEqual(
      deployment
    );
  });
});


describe("Deployment list hydration", () => {
  beforeEach(() => initPinia());

  it.each(["finish", "delete", "new"])("preserves a %s event during a list fetch", async (kind) => {
    const store = useDeployments();
    let respond!: (value: any) => void;
    // The finish reloads the row (limit=1) once; that answer is empty here.
    const get = (url: string) => url.startsWith("deployments/?limit=1&")
      ? Promise.resolve([]) : new Promise((resolve) => (respond = resolve));
    store.client = { get } as any;
    if (kind !== "new") store.onMessage(deployment as any);
    const fetching = store.fetchDeployments();
    const newer = pythonToJavascript({
      ...apiDeployment,
      finished: "2021-11-23T10:03:05.000000",
      deleted: kind === "delete",
    });
    store.onMessage(newer as any);
    respond([apiDeployment]);
    await fetching;
    await flushPromises();
    if (kind === "delete") {
      expect(store.deployments[1]).toBeUndefined();
    } else {
      expect(store.deployments[1]).toStrictEqual(newer);
    }
    expect(store.pendingFetches).toEqual([]);
  });

  it("allows an ordinary refresh of an existing row", async () => {
    const store = useDeployments();
    store.onMessage(deployment as any);
    const newer = { ...apiDeployment, finished: "2021-11-23T10:03:05.000000" };
    store.client = { get: vi.fn().mockResolvedValue([newer]) } as any;
    await store.fetchDeployments();
    expect(store.deployments[1]).toStrictEqual(pythonToJavascript(newer));
  });
});
