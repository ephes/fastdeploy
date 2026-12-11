import { defineStore, acceptHMRUpdate } from "pinia";
import { markRaw } from "vue";

import { getClient, HttpClient } from "./httpClient";
import { rememberSession } from "./session";
import { useServices } from "./service";
import { useSteps } from "./step";
import { deploymentSnapshot, deploymentPage } from "../restAdmission";
import { Deployment, Message, DeploymentById } from "../typings";

const HISTORY_PAGE_SIZE = 50;
const MAX_HISTORY_ROWS = 200;
const MAX_RETIRED_FINISHES = 100;
export const POSTGRES_INTEGER_MAX = 2147483647;

export class DeploymentServiceChangedError extends Error {
  constructor() {
    super("The service changed while preparing the deployment. Select the service again to retry.");
  }
}

/**
 * Whether `known`'s result still holds for another copy `next` of the same deployment, whatever
 * their order: `failed` always (a failed step is never removed), and any result of a finished
 * deployment for a finished copy (a finish is terminal).
 */
function keepsResult(known: Deployment, next: Deployment): boolean {
  return known.result === 'failed' || (!!known.result && !!known.finished && !!next.finished);
}

/**
 * This store can be used to start deployments and holds information
 * about deployments.
 */
export const useDeployments = defineStore("deployments", {
  state: () => {
    return {
      /**
       * Look up deployments by id.
       */
      deployments: {} as DeploymentById,
      displayedDeploymentId: null as number | null,
      retiredThrough: 0,
      pendingFetches: [] as Set<number>[],
      pendingStarts: [] as Set<number>[],
      /** Finishes refused by the retirement fence, kept for a row admitted later as unfinished. */
      retiredFinishes: markRaw(new Map<number, Deployment>()),
      /** Latest single-row request per deployment id (fetchDeployment). */
      recordRequests: markRaw(new Map<number, symbol>()),
      pendingStartDeletions: markRaw(new Set<Set<number>>()),
      historyIds: [] as number[],
      /** A reconnect refresh whose global history recovery has not completed yet. */
      historyRecovery: null as { ownsRefresh: () => boolean } | null,
      /** Depth of the global window when another filter replaced it, restored by a pending recovery. */
      globalHistoryPages: 0,
      historyRestorePages: null as number | null,
      /** Exclusive upper bound of a historical window, also used to replay it on reconnect. */
      historyWindowBeforeId: null as number | null,
      historyBeforeId: null as number | null,
      /** Undefined selects all services. Null suspends history for an invalid route filter. */
      historyServiceId: undefined as number | undefined | null,
      historyHasMore: true,
      historyLoading: false,
      historyError: "",
      historyRetryAppend: false,
      historyGeneration: 0,
      client: getClient(),
    };
  },
  getters: {
    historyWindowFull: (state) => state.historyIds.length >= MAX_HISTORY_ROWS,
    historyDeployments: (state): Deployment[] => state.historyIds
      .map((id) => state.deployments[id])
      .filter((deployment) => !!deployment && (state.historyServiceId === undefined || deployment.serviceId === state.historyServiceId))
      .sort((a, b) => b.id - a.id),
    /**
     * Get deployments optionally filtered by service id.
     *
     * @param serviceId {number}
     * @returns {DeploymentById}
     */
    getDeploymentsByService:
      (state) =>
      (serviceId?: number): DeploymentById => {
        if (serviceId) {
          return Object.fromEntries(
            Object.entries(state.deployments).filter(
              ([deploymentId, deployment]) => deployment.serviceId === serviceId
            )
          );
        } else {
          return state.deployments;
        }
      },
    serviceProgress(state) {
      const active = new Map<number, DeploymentById>();
      const lastFinished = new Map<number, Deployment>();
      for (const deployment of Object.values(state.deployments)) {
        const { serviceId, id, finished } = deployment;
        if (!finished) {
          const runs = active.get(serviceId) ?? {};
          runs[id] = deployment;
          active.set(serviceId, runs);
        } else {
          const last = lastFinished.get(serviceId);
          const completion = finished.getTime();
          const lastCompletion = last?.finished?.getTime();
          if (!last || lastCompletion === undefined || completion > lastCompletion
              || (completion === lastCompletion && id > last.id)) {
            lastFinished.set(serviceId, deployment);
          }
        }
      }
      return { active, lastFinished };
    },
    getActiveDeploymentsByService(): (serviceId: number) => DeploymentById {
      return (serviceId) => this.serviceProgress.active.get(serviceId) ?? {};
    },
    /**
     * Get finished vs all step count by deployment id.
     *
     * @param deploymentId {number}
     * @returns [number, number]
     */
    getFinishedVsAllSteps: (state) => (deploymentId: number): [number, number] => {
      const stepsStore = useSteps();
      let [finishedSteps, allSteps] = [0, 0];
      const steps = stepsStore.stepsByDeployment[deploymentId] ?? {};
      for (const stepId in steps) {
        const step = steps[stepId];
        if (step.finished) {
          finishedSteps++;
        }
        allSteps++;
      }
      return [finishedSteps, allSteps];
    }
  },
  actions: {
    /** A finish is terminal: admit a row with the finish the retirement fence refused for it. */
    withRetiredFinish(deployment: Deployment): Deployment {
      const finish = deployment.finished ? undefined : this.retiredFinishes.get(deployment.id);
      // Kept after use: the admitted row can be evicted again before a stale page returns.
      if (!finish) return deployment;
      useSteps().finishDeployment(deployment.id);
      return finish;
    },
    /** `next` (an event or REST row) with the cached row's result where that result still holds. */
    withLastingResult(next: Deployment): Deployment {
      const known = this.deployments[next.id];
      return known && known.result !== next.result && keepsResult(known, next) ? { ...next, result: known.result } : next;
    },
    /** Give a cached row the lasting result of a REST row that lost to an event (`withLastingResult` reversed). */
    adoptResult(row: Deployment) {
      const cached = this.deployments[row.id];
      if (cached && cached.result !== row.result && keepsResult(row, cached)) {
        this.deployments[row.id] = { ...cached, result: row.result };
      }
    },
    /** All pinned ids at once, so pruning checks membership without rescanning history. */
    pinnedIds(): Set<number> {
      const pinned = new Set(this.historyIds);
      if (this.displayedDeploymentId !== null) pinned.add(this.displayedDeploymentId);
      for (const id in this.deployments) {
        if (!this.deployments[id].finished) pinned.add(Number(id));
      }
      return pinned;
    },
    pruneHistory() {
      // The displayed window is finite even when live events keep arriving.
      const clipped = this.historyIds.length > MAX_HISTORY_ROWS;
      this.historyIds = this.historyIds.sort((a, b) => b - a).slice(0, MAX_HISTORY_ROWS);
      if (clipped) {
        this.historyBeforeId = this.historyIds[MAX_HISTORY_ROWS - 1];
        this.historyHasMore = true;
      }
      const pinned = this.pinnedIds();
      const inactive = Object.keys(this.deployments).map(Number).filter(id => !pinned.has(id));
      for (const id of inactive.slice(0, Math.max(0, inactive.length - 100))) {
        delete this.deployments[id];
        this.retiredThrough = Math.max(this.retiredThrough, id);
        useSteps().evictDeployment(id);
      }
      useSteps().pruneHistory();
    },
    /**
     * Support for HMR
     * @param {any} meta
     */
    useHMRUpdate(meta: any) {
      if (meta.hot) {
        meta.hot.accept(acceptHMRUpdate(useDeployments, meta.hot));
      }
    },
    /**
     * Start a deployment. First step is to fetch a service token
     * from the backend. The origin of the deployment is set to frontend.
     *
     * Then use the service token to start the deployment.
     *
     * The response is converted like every other deployment (camel case
     * keys, dates), so the new row is found by its serviceId right away.
     * It is the oldest state the deployment ever had: if the websocket
     * (or a list fetch) already delivered the row, that one is kept and
     * returned instead of being replaced by the start response.
     * A deletion observed while the POST is pending rejects the acknowledgement.
     *
     * The service token authorizes only this request.
     *
     * Returns null if token issuance fails; the services store keeps the error.
     * Also returns null when the login session ended while waiting (logout,
     * or another login): the caller belongs to a session that is over
     * and must not act on the result, e.g. navigate to the deployment.
     * If that happens before the request was sent, it is not sent.
     *
     * @param serviceName {string} the name of the service to deploy
     * @param client {HttpClient} the http client to use - settable for testing
     * @param onTokenError optional request-local token error feedback
     * @returns deployment {Deployment | null} the started deployment, null on issuance failure or session end
     */
    async startDeployment(
      serviceName: string,
      client: HttpClient = getClient(),
      onTokenError?: (message: string) => void
    ): Promise<Deployment | null> {
      const isCurrentSession = rememberSession();
      const servicesStore = useServices();
      const loadedServiceId = () => Object.values(servicesStore.services).find(service => service.name === serviceName)?.id;
      const requestedServiceId = loadedServiceId();
      if (requestedServiceId === undefined) {
        // Without the service identity the started row cannot be admitted; never launch blind.
        throw new Error("Service is not loaded. Refresh services before deploying.");
      }
      const serviceToken = await servicesStore.fetchServiceToken(
        serviceName,
        "frontend",
        1,
        onTokenError
      );
      if (!isCurrentSession() || !serviceToken) {
        return null;
      }
      if (loadedServiceId() !== requestedServiceId) {
        throw new DeploymentServiceChangedError();
      }
      const pending = this.pendingStartDeletions;
      const deletedMeanwhile = new Set<number>();
      pending.add(deletedMeanwhile);
      let response: unknown;
      try {
        response = await client.post<unknown>("deployments/", undefined, {
          headers: { Authorization: `Bearer ${serviceToken}` },
        });
      } finally {
        pending.delete(deletedMeanwhile);
      }
      if (!isCurrentSession()) {
        // started, but the session it was started in is over
        return null;
      }
      let started: Deployment;
      try {
        started = deploymentSnapshot(response, requestedServiceId);
        if (started.deleted) throw new Error();
      } catch {
        throw new Error("Deployment outcome is uncertain. Refresh history before retrying.");
      }
      if (deletedMeanwhile.has(started.id)) {
        throw new Error("Deployment was deleted. Refresh history before retrying.");
      }
      // A history request already in flight must not delete the new row, but it
      // may still replace it with the (newer) server state of that row.
      for (const pending of this.pendingStarts) pending.add(started.id);
      const known = this.deployments[started.id];
      if (known) {
        return known;
      }
      const admitted = this.withRetiredFinish(started);
      this.deployments[started.id] = admitted;
      this.pruneHistory();
      return admitted;
    },
    /**
     * Load one deployment's record, for a detail page opened without it (reload, bookmark).
     *
     * Uses the history endpoint with `limit=1` below `id + 1`: the user session may read it,
     * while `GET /deployments/{id}` needs a service token. Only the latest request for an id
     * publishes. The row is admitted like a history page row: events received meanwhile win and
     * a finish is never reopened; nothing is published after the session ended. The row is not
     * added to the history window. Returns whether the deployment exists; throws on a failed or
     * invalid response.
     */
    async fetchDeployment(id: number): Promise<boolean> {
      const isCurrentSession = rememberSession();
      const request = Symbol(`deployment ${id}`);
      this.recordRequests.set(id, request);
      const changed = markRaw(new Set<number>());
      this.pendingFetches.push(changed);
      try {
        const params = new URLSearchParams({ limit: "1" });
        // The newest deployment needs no cursor; the backend caps before_id at the storage range.
        const beforeId = id < POSTGRES_INTEGER_MAX ? id + 1 : null;
        if (beforeId !== null) params.set("before_id", String(beforeId));
        const response = await this.client.get<unknown>(`deployments/?${params}`);
        const [row] = deploymentPage(response, undefined, beforeId);
        const known = this.deployments[id];
        if (!isCurrentSession() || this.recordRequests.get(id) !== request) return !!known;
        if (!row || row.id !== id) return !!known;
        if (!changed.has(id) && !(known?.finished && !row.finished)) {
          const deployment = this.withLastingResult(this.withRetiredFinish(row));
          this.deployments[id] = deployment;
          if (deployment.finished) useSteps().finishDeployment(id);
          this.pruneHistory();
        }
        this.adoptResult(row);
        return !!this.deployments[id];
      } finally {
        if (this.recordRequests.get(id) === request) this.recordRequests.delete(id);
        this.pendingFetches = this.pendingFetches.filter((pending) => pending !== changed);
      }
    },
    /** Show another filter's window: drop its rows, cursor and requests at once. */
    selectHistory(serviceId: number | undefined | null) {
      if (serviceId === this.historyServiceId) return;
      if (this.historyServiceId === undefined) {
        this.globalHistoryPages = Math.max(this.globalHistoryPages, this.historyRestorePages ?? 0,
          Math.ceil(this.historyIds.length / HISTORY_PAGE_SIZE));
      }
      this.historyGeneration++;
      this.historyServiceId = serviceId;
      this.historyWindowBeforeId = null;
      this.historyIds = [];
      this.historyBeforeId = null;
      this.historyHasMore = false;
      this.historyLoading = false;
      this.historyError = "";
      this.historyRetryAppend = false;
      this.historyRestorePages = null;
    },
    openHistory(serviceId: number | undefined | null) {
      this.selectHistory(serviceId);
      this.resetHistoryWindow(null);
      if (serviceId === null) return;
      const recovery = this.historyRecovery;
      if (serviceId === undefined && recovery?.ownsRefresh()) return this.restoreHistory(recovery.ownsRefresh);
      // Keep the saved depth while a replaced socket's recovery waits for its successor.
      if (serviceId === undefined && !recovery) this.globalHistoryPages = 0;
      return this.fetchDeployments(serviceId);
    },
    resetHistoryWindow(beforeId: number | null) {
      if (beforeId === this.historyWindowBeforeId) return;
      this.historyWindowBeforeId = beforeId;
      this.historyBeforeId = null;
      this.historyIds = [];
      this.historyRestorePages = null;
    },
    olderHistory() {
      if (this.historyServiceId === null || this.historyLoading || !this.historyWindowFull || !this.historyHasMore) return;
      if (this.historyServiceId === undefined && this.historyWindowBeforeId === null) {
        this.globalHistoryPages = MAX_HISTORY_ROWS / HISTORY_PAGE_SIZE;
      }
      this.resetHistoryWindow(this.historyIds[MAX_HISTORY_ROWS - 1]);
      return this.fetchDeployments(this.historyServiceId);
    },
    /** The shared cache is the global window: return to it and finish a deferred global recovery. */
    leaveHistory() {
      if (this.historyServiceId === undefined) {
        if (this.historyWindowBeforeId !== null) return this.openHistory(undefined);
        return;
      }
      this.selectHistory(undefined);
      const recovery = this.historyRecovery;
      if (recovery?.ownsRefresh()) return this.restoreHistory(recovery.ownsRefresh);
    },
    /**
     * Restore the visible window after a reconnect. A filtered or invalid view restores only its own
     * rows; global recovery stays pending (historyRecovery) until a global restore completes.
     */
    async restoreHistory(ownsRefresh: () => boolean) {
      const recovery = markRaw({ ownsRefresh });
      this.historyRecovery = recovery;
      const serviceId = this.historyServiceId;
      if (serviceId === null) return;
      const pages = Math.min(MAX_HISTORY_ROWS / HISTORY_PAGE_SIZE, Math.max(1, this.historyRestorePages ?? 0,
        Math.ceil(this.historyIds.length / HISTORY_PAGE_SIZE), serviceId === undefined && this.historyWindowBeforeId === null ? this.globalHistoryPages : 0));
      const firstPage = this.fetchDeployments(serviceId, false, ownsRefresh);
      const generation = this.historyGeneration;
      this.historyRestorePages = pages;
      const isCurrent = () => ownsRefresh() && generation === this.historyGeneration;
      await firstPage;
      for (let page = 1; page < pages && isCurrent() && this.historyHasMore && !this.historyError; page++) {
        await this.fetchDeployments(serviceId, true, ownsRefresh);
      }
      if (isCurrent() && !this.historyError) {
        this.historyRestorePages = null;
        if (serviceId === undefined && this.historyWindowBeforeId === null && this.historyRecovery === recovery) {
          this.historyRecovery = null;
          this.globalHistoryPages = 0;
        }
      }
    },
    retryHistory() {
      if (this.historyServiceId === null || this.historyLoading || !this.historyError) return;
      if (this.historyRetryAppend && this.historyWindowFull) return this.olderHistory();
      return this.fetchDeployments(this.historyServiceId, this.historyRetryAppend);
    },
    /** Replace the history window or append one bounded page. */
    async fetchDeployments(serviceId?: number, loadMore = false, ownsRefresh: () => boolean = () => true) {
      if (loadMore && (this.historyLoading || !this.historyHasMore || this.historyWindowFull)) return;
      const isCurrentSession = rememberSession();
      if (!loadMore) {
        this.historyGeneration++;
        this.historyServiceId = serviceId;
        this.historyRestorePages = null;
      }
      const requestedServiceId = this.historyServiceId;
      if (requestedServiceId === null) return;
      const generation = this.historyGeneration;
      const ownsHistory = () => isCurrentSession() && generation === this.historyGeneration;
      const isCurrent = () => ownsHistory() && ownsRefresh();
      // A refresh that loses its owner must settle with retry feedback.
      const reportFailure = () => {
        if (!ownsHistory()) return;
        // Failed requests leave historyBeforeId at the cursor they used.
        this.historyRetryAppend = loadMore;
        this.historyError = "Could not load deployment history. Try again.";
      };
      const changed = markRaw(new Set<number>());
      const startedMeanwhile = markRaw(new Set<number>());
      this.pendingFetches.push(changed);
      this.pendingStarts.push(startedMeanwhile);
      this.historyLoading = true;
      this.historyError = "";
      this.historyRetryAppend = false;
      const beforeId = loadMore ? this.historyBeforeId : this.historyWindowBeforeId;
      const params = new URLSearchParams({ limit: String(HISTORY_PAGE_SIZE) });
      if (requestedServiceId !== undefined) params.set("service_id", String(requestedServiceId));
      if (beforeId !== null) params.set("before_id", String(beforeId));
      try {
        const response = await this.client.get<unknown>(`deployments/?${params}`);
        if (!isCurrent()) {
          reportFailure();
          return;
        }
        // Live rows filled the window meanwhile and moved its cursor; this page continues the old one.
        if (loadMore && this.historyBeforeId !== beforeId) return;
        const deployments = deploymentPage(response, requestedServiceId, beforeId);
        const historyIds = new Set(this.historyIds);
        if (!loadMore) {
          for (const id of historyIds) {
            const matchesService = requestedServiceId === undefined || this.deployments[id]?.serviceId === requestedServiceId;
            if (!matchesService || (!changed.has(id) && !startedMeanwhile.has(id))) historyIds.delete(id);
          }
          this.historyBeforeId = null;
        }
        const present = new Set(deployments.map(deployment => deployment.id));
        const oldest = deployments.length === HISTORY_PAGE_SIZE ? deployments[deployments.length - 1].id : 0;
        const upper = beforeId;
        for (const deployment of Object.values(this.deployments)) {
          if ((requestedServiceId === undefined || deployment.serviceId === requestedServiceId)
              && deployment.id >= oldest && (upper === null || deployment.id < upper)
              && !present.has(deployment.id) && !changed.has(deployment.id)
              && !startedMeanwhile.has(deployment.id)) {
            historyIds.delete(deployment.id);
            if (deployment.id !== this.displayedDeploymentId) {
              delete this.deployments[deployment.id];
              useSteps().evictDeployment(deployment.id);
            }
          }
        }
        for (const page of deployments) {
          // Neither a stale page row nor a refused event may reopen a finished deployment.
          const deployment = changed.has(page.id) ? page : this.withRetiredFinish(page);
          if (!changed.has(deployment.id) && !(this.deployments[deployment.id]?.finished && !deployment.finished)) {
            this.deployments[deployment.id] = this.withLastingResult(deployment);
            if (deployment.finished) useSteps().finishDeployment(deployment.id);
          }
          this.adoptResult(page);
          if (this.deployments[deployment.id]) historyIds.add(deployment.id);
        }
        this.historyIds = [...historyIds];
        // Advance using the server page even when an event deleted its last row.
        if (deployments.length) this.historyBeforeId = deployments[deployments.length - 1].id;
        this.historyHasMore = deployments.length === HISTORY_PAGE_SIZE;
        if (this.historyHasMore && this.historyBeforeId !== null) {
          // First-page events arrived before a cursor existed: hide older gaps.
          const oldestId = this.historyBeforeId;
          this.historyIds = this.historyIds.filter((id) => id >= oldestId);
        }
        this.pruneHistory();
      } catch {
        reportFailure();
      } finally {
        this.pendingFetches = this.pendingFetches.filter((pending) => pending !== changed);
        this.pendingStarts = this.pendingStarts.filter((pending) => pending !== startedMeanwhile);
        if (ownsHistory()) this.historyLoading = false;
      }
    },
    /**
     * Event handler which is triggered by a message from the backend
     * which has the type "deployment". Deployments from other origins
     * like GitHub or other frontends should also be visible. They are
     * received by this event handler.
     *
     * @param message {Message} the message which is received from the backend
     */
    onMessage(message: Message) {
      if (message.type === "deployment") {
        const deployment = message as Deployment;
        if (!deployment.deleted) {
          if (!this.deployments[deployment.id] && deployment.id <= this.retiredThrough) {
            // A pending page or start acknowledgement may still admit the row unfinished.
            if (deployment.finished) {
              this.retiredFinishes.delete(deployment.id);
              this.retiredFinishes.set(deployment.id, deployment);
              for (const id of this.retiredFinishes.keys()) {
                if (this.retiredFinishes.size <= MAX_RETIRED_FINISHES) break;
                this.retiredFinishes.delete(id);
              }
            }
            return;
          }
          // Starts can publish after another request has already committed/published a finish.
          if (this.deployments[deployment.id]?.finished && !deployment.finished) return;
        }
        for (const pending of this.pendingFetches) pending.add(deployment.id);
        if (deployment.deleted) {
          for (const pending of this.pendingStartDeletions) pending.add(deployment.id);
          this.retiredFinishes.delete(deployment.id);
          this.retiredThrough = Math.max(this.retiredThrough, deployment.id);
          useSteps().evictDeployment(deployment.id);
          delete this.deployments[deployment.id];
          this.historyIds = this.historyIds.filter((id) => id !== deployment.id);
        } else {
          const known = this.deployments[deployment.id];
          const wasRunning = known?.finished === null;
          // A delayed start or a (repeated) finish event keeps a result that still holds.
          const admitted = this.withLastingResult(this.withRetiredFinish(deployment));
          this.deployments[deployment.id] = admitted;
          if (this.historyWindowBeforeId === null
              && (this.historyServiceId === undefined || deployment.serviceId === this.historyServiceId)
              && (this.historyBeforeId === null || deployment.id > this.historyBeforeId)
              && !this.historyIds.includes(deployment.id)) {
            this.historyIds.push(deployment.id);
          }
          // Events carry no result: reload a history row this event finished; it shows "Finished" until then.
          if (wasRunning && admitted.finished && this.historyIds.includes(deployment.id)) {
            void this.fetchDeployment(deployment.id).catch(() => undefined);
          }
        }
        this.pruneHistory();
      }
    },
  },
});
