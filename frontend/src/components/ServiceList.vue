<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch, watchEffect } from 'vue';
import { useRouter, type RouteLocationRaw } from 'vue-router';

import { useAuth } from '../stores/auth';
import { useServices } from '../stores/service';
import { DeploymentServiceChangedError, useDeployments } from '../stores/deployment';
import { rememberSession } from '../stores/session';
import { useSteps } from '../stores/step';
import { isId } from '../wireValues';
import ProgressCount from './ProgressCount.vue';

const serviceStore = useServices();
const nameFilter = ref('');
// Lower then upper case folds context-dependent forms (final sigma) to one letter on both sides.
const foldCase = (text: string) => text.toLowerCase().toUpperCase();
const visibleServices = computed(() => {
  const query = foldCase(nameFilter.value.trim());
  const services = serviceStore.getServices;
  return query ? services.filter(service => foldCase(service.name).includes(query)) : services;
});
const deploymentStore = useDeployments();
const router = useRouter();
const auth = useAuth();
// Only a hint from GET /users/me: while it is unknown every button stays usable and the server decides.
const notAdmin = computed(() => auth.isAdmin === false);
let viewActive = true;
onBeforeUnmount(() => { viewActive = false; });
const stepsStore = useSteps();
// Live events only report changes, so the activity column also needs the runs from before this login ...
onMounted(() => { void deploymentStore.openHistory(undefined); });
// ... and the whole step list of each running one to count against. One request at a time, each run once per visit.
const requestedSteps = new Set<number>();
const nextRunWithoutSteps = () => Object.values(deploymentStore.deployments)
  .find(({ id, finished }) => !finished && !stepsStore.inventoryComplete[id] && !requestedSteps.has(id))?.id;
let loadingSteps = false;
watch(nextRunWithoutSteps, async () => {
  if (loadingSteps) return;
  loadingSteps = true;
  for (let id = nextRunWithoutSteps(); viewActive && id !== undefined; id = nextRunWithoutSteps()) {
    requestedSteps.add(id);
    await stepsStore.fetchStepsFromDeployment(id).catch(() => { /* the row still says Running, without a count */ });
  }
  loadingSteps = false;
}, { immediate: true });
const pendingStarts = reactive<Record<number, boolean>>({});
const startErrors = reactive<Record<number, string>>({});
const startSelectionError = ref('');
const hiddenActionCount = computed(() => {
  const services = serviceStore.getServices;
  if (visibleServices.value.length === services.length) return 0;
  const visibleIds = new Set(visibleServices.value.map(service => service.id));
  return services.filter(({ id }) => !visibleIds.has(id) && (
    pendingStarts[id] || startErrors[id] || serviceStore.pendingDeletes.has(id) || serviceStore.deleteErrors[id]
  )).length;
});

// A conflict offers navigation only for the most recent launch and its service/session.
interface SelectedStart {
  id: number;
  name: string;
  isCurrentSession: () => boolean;
  link?: { to: RouteLocationRaw; label: string };
}
const selectedStart = shallowRef<SelectedStart>();
watchEffect(() => {
  const start = selectedStart.value;
  if (start && (!start.isCurrentSession() || serviceStore.services[start.id]?.name !== start.name)) {
    selectedStart.value = undefined;
    delete startErrors[start.id];
  }
}, { flush: 'sync' });

async function deleteService(id: number, name: string) {
  if (serviceStore.pendingDeletes.has(id)) return;
  if (!window.confirm(`Delete service "${name}" and its deployment history?`)) return;
  await serviceStore.deleteService(id);
}

async function forceSync() {
  if (serviceStore.syncPending) return;
  const refusal = serviceStore.syncRefusal;
  if (!refusal?.wouldDelete.length) return;
  const names = refusal.wouldDelete.join(", ");
  if (window.confirm(`Force the services sync? This can delete ${names} together with their deployment history.`)) {
    await serviceStore.syncServices(refusal.confirmation);
  }
}

async function startDeployment(id: number, serviceName: string) {
  if (pendingStarts[id]) return;
  pendingStarts[id] = true;
  startErrors[id] = '';
  startSelectionError.value = '';
  const isCurrentSession = rememberSession();
  const start = reactive<SelectedStart>({ id, name: serviceName, isCurrentSession });
  selectedStart.value = start;
  const launchRoute = router.currentRoute.value;
  const ownsView = () => viewActive && router.currentRoute.value === launchRoute && isCurrentSession();
  try {
    const deployment = await deploymentStore.startDeployment(serviceName, undefined, message => {
      if (ownsView()) startErrors[id] = `Could not start ${serviceName}: ${message}`;
    });
    if (!ownsView()) return;
    if (!deployment) {
      if (!startErrors[id]) startErrors[id] = `Could not obtain a deployment token for ${serviceName}. Check permissions and retry.`;
      return;
    }
    await router.push({ name: 'deployment-detail', params: { id: deployment.id } });
  } catch (error: any) {
    if (!ownsView()) return;
    if (error instanceof DeploymentServiceChangedError) {
      startSelectionError.value = `Could not start ${serviceName}: ${error.message}`;
    } else if (error?.response?.status === 409) {
      // 409 covers a running deployment and an orphan backlog; without a readable reason say neither.
      const detail = error.body?.detail;
      if (serviceStore.services[id]?.name !== serviceName) return;
      if (detail?.code === 'orphan_backlog') {
        startErrors[id] = `Open deployment history to reconcile orphaned deployments, then retry starting ${serviceName}.`;
        start.link = { to: { name: 'deployment-list', query: { serviceId: id } }, label: `History of ${serviceName}` };
      } else if (detail?.code === undefined && isId(detail?.deployment_id)) {
        startErrors[id] = `A deployment is already running for ${serviceName}. Check its history before retrying.`;
        start.link = { to: { name: 'deployment-detail', params: { id: detail.deployment_id } }, label: `Open deployment #${detail.deployment_id}` };
      } else {
        startErrors[id] = `The server refused to start ${serviceName}. Check its history before retrying.`;
      }
    } else {
      startErrors[id] = `Could not confirm deployment start for ${serviceName}. Check its history before retrying.`;
    }
  } finally {
    delete pendingStarts[id];
  }
}
</script>

<template>
  <div>
    <div class="page-head">
      <div>
        <h1>Services</h1>
        <p v-if="serviceStore.getAvailableServiceNames.length" class="sub">
          Not added yet: {{ serviceStore.getAvailableServiceNames.join(", ") }}
        </p>
      </div>
      <div>
        <!-- Offered without new names too: sync also applies edited and removed definitions. -->
        <button :disabled="serviceStore.syncPending || notAdmin" title="Read the service definitions from disk again"
          @click="serviceStore.syncServices()">{{ serviceStore.syncPending ? 'Syncing…' : 'sync' }}</button>
      </div>
    </div>
    <div class="notices">
      <p v-if="notAdmin" class="notice admin-hint" role="note">
        Only administrators can deploy, sync or delete services and issue service tokens.
        Those buttons are disabled for you.
      </p>
      <p v-if="serviceStore.serviceNamesLoading" role="status">Loading service names…</p>
      <p v-if="serviceStore.serviceNamesError" role="alert">
        {{ serviceStore.serviceNamesError }}
        <button @click="serviceStore.fetchServiceNames()">Retry service names</button>
      </p>
      <div v-if="serviceStore.syncRefusal" class="sync-refusal" role="alert">
        <p class="notice-title">Services sync refused: {{ serviceStore.syncRefusal.message }}</p>
        <p v-if="serviceStore.syncRefusal.wouldDelete.length">
          Services that would be deleted: <strong>{{ serviceStore.syncRefusal.wouldDelete.join(", ") }}</strong>
        </p>
        <div class="notice-actions">
          <button class="quiet" @click="serviceStore.syncRefusal = null">dismiss</button>
          <button v-if="serviceStore.syncRefusal.wouldDelete.length" class="danger-solid force" :disabled="serviceStore.syncPending || notAdmin" @click="forceSync()">force sync</button>
          <button v-else :disabled="serviceStore.syncPending || notAdmin" @click="serviceStore.syncServices()">retry sync</button>
        </div>
      </div>
      <div v-if="serviceStore.syncErrorMessage" class="sync-error" role="alert">
        {{ serviceStore.syncErrorMessage }}
      </div>
      <div v-if="serviceStore.syncReceipt" class="sync-receipt notice ok" role="status">
        <p class="notice-title">Services synced.</p>
        <p v-if="serviceStore.syncReceipt.updated.length">Updated {{ serviceStore.syncReceipt.updated.join(", ") }}</p>
        <p v-if="serviceStore.syncReceipt.deleted.length">Deleted {{ serviceStore.syncReceipt.deleted.join(", ") }}</p>
        <template v-if="serviceStore.syncReceipt.skipped.length">
          <p>Skipped services</p>
          <ul>
            <li v-for="service in serviceStore.syncReceipt.skipped" :key="service.name">
              {{ service.name }} · {{ service.reason }}
            </li>
          </ul>
        </template>
      </div>
      <p v-if="serviceStore.servicesError" role="alert">
        {{ serviceStore.servicesError }}
        <button @click="serviceStore.fetchServices()">Retry services</button>
      </p>
      <p v-if="deploymentStore.historyError" class="history-error" role="alert">
        {{ deploymentStore.historyError }}
        <button @click="deploymentStore.retryHistory()">Retry history</button>
      </p>
      <div v-if="serviceStore.serviceTokenErrorMessage" role="alert">
        {{ serviceStore.serviceTokenErrorMessage }}
      </div>
      <p v-if="startSelectionError" role="alert">{{ startSelectionError }}</p>
    </div>
    <div class="service-filter">
      <label for="service-name-filter">Filter by service name</label>
      <input id="service-name-filter" v-model="nameFilter" type="search">
      <button type="button" @click="nameFilter = ''">Clear filter</button>
      <span class="muted" role="status">
        <template v-if="serviceStore.getServices.length">
          {{ visibleServices.length }} of {{ serviceStore.getServices.length }} services<span v-if="!visibleServices.length"> · No matching services.</span>
          <span v-if="hiddenActionCount">
            · Clear filter to see action status for {{ hiddenActionCount }} hidden {{ hiddenActionCount === 1 ? 'service' : 'services' }}.
          </span>
        </template>
        <template v-else-if="!serviceStore.servicesLoading && !serviceStore.servicesError">No services yet.</template>
      </span>
    </div>
    <div class="panel">
      <table class="service-list data-table" role="table">
        <thead role="rowgroup"><tr class="head-row" role="row">
          <th role="columnheader">Service</th>
          <th role="columnheader">Activity</th>
          <th role="columnheader"><span class="sr-only">Pages</span></th>
          <th role="columnheader"><span class="sr-only">Deploy</span></th>
          <th role="columnheader"><span class="sr-only">Delete</span></th>
        </tr></thead>
        <tbody role="rowgroup"><tr v-for="service of visibleServices" :key="service.id" class="list-service" role="row">
          <td class="name" role="cell">{{ service.name }}</td>
          <td class="activity" role="cell">
            <progress-count :service="service"/>
          </td>
          <td class="pages" role="cell">
            <router-link
              :to="{ name: 'deployment-list', query: { serviceId: service.id } }"
              :aria-label="`History of ${service.name}`"
            >History</router-link>
            <router-link
              :to="{ name: 'service-detail', params: { id: service.id } }"
              :aria-label="`Service token for ${service.name}`"
            >Token</router-link>
          </td>
          <td class="deploy" role="cell">
            <button class="primary" :aria-label="`Deploy ${service.name}`" :disabled="pendingStarts[service.id] || notAdmin"
              @click="startDeployment(service.id, service.name)">{{ pendingStarts[service.id] ? 'Starting…' : 'deploy' }}</button>
            <p v-if="startErrors[service.id]" role="alert">
              {{ startErrors[service.id] }}
              <router-link v-if="selectedStart?.id === service.id && selectedStart.link" :to="selectedStart.link.to">{{ selectedStart.link.label }}</router-link>
            </p>
          </td>
          <td class="delete" role="cell">
            <button class="danger" :aria-label="`Delete ${service.name}`" :disabled="serviceStore.pendingDeletes.has(service.id) || notAdmin"
              @click="deleteService(service.id, service.name)">{{ serviceStore.pendingDeletes.has(service.id) ? 'Deleting…' : 'delete' }}</button>
            <p v-if="serviceStore.deleteErrors[service.id]" role="alert">{{ serviceStore.deleteErrors[service.id] }}</p>
          </td>
        </tr></tbody>
      </table>
    </div>
  </div>
</template>
<style scoped>
.notice-title { font-weight: 600; }
.sync-receipt ul { margin: 0.25rem 0 0; padding-left: 1.2rem; }
/* Keep the destructive choice away from the harmless one. */
.sync-refusal .notice-actions { justify-content: space-between; }

.service-filter { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; margin-bottom: 1rem; }

.name {
  font-weight: 650;
  font-size: 1rem;
  min-width: 11rem;
  overflow-wrap: anywhere;
}
.pages { width: 1%; white-space: nowrap; }
.pages a + a { margin-left: 1.1rem; }
.deploy, .delete { text-align: right; }
.deploy { width: 1%; }
/* Delete stands apart from deploy, behind a rule of its own. */
.delete {
  width: 1%;
  padding-left: 0.75rem;
  border-left: 1px solid var(--line);
}
.list-service [role="alert"] {
  min-width: 10rem;
  margin-top: 0.5rem;
  white-space: normal;
  text-align: left;
  font-size: 0.875rem;
}
.list-service:hover > td { background: var(--surface-sunk); }

@media (max-width: 65.99rem) {
  .service-list, .service-list tbody, .service-list tr, .service-list td { display: block; }
  /* Out of sight, still announced as column headers. */
  .service-list thead {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  /* Two lines per service: name and deploy, then the links and delete. */
  .service-list .list-service {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.15rem 1rem;
    padding: 0.7rem 1rem 0.4rem;
    border-bottom: 1px solid var(--line);
  }
  .service-list .list-service:last-child { border-bottom: 0; }
  .service-list td {
    width: auto;
    min-width: 0;
    padding: 0;
    border: 0;
  }
  .list-service:hover > td { background: none; }
  .service-list .name { order: 1; flex: 1 1 0; }
  .service-list .deploy { order: 2; flex: none; max-width: 100%; }
  .service-list .activity { order: 3; flex: 0 0 100%; }
  .service-list .pages { order: 4; flex: 1 1 0; }
  .pages a { display: inline-block; padding: 0.4rem 0; }
  /* Opposite corner from deploy, smaller and quiet. */
  .service-list .delete { order: 5; flex: none; max-width: 100%; }
  .delete button { min-height: 2rem; padding: 0.25rem 0.6rem; font-size: 0.875rem; }
  /* A cell with an error message takes a line of its own. */
  .service-list .deploy:has([role="alert"]),
  .service-list .delete:has([role="alert"]) { flex-basis: 100%; }
  .list-service [role="alert"] { min-width: 0; margin: 0.4rem 0; }
}
</style>
