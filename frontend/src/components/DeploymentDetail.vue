<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount, onMounted } from 'vue';
import { useRoute } from 'vue-router';
import { POSTGRES_INTEGER_MAX, useDeployments } from '../stores/deployment';
import { useSteps } from '../stores/step';
import { useServices } from '../stores/service';
import { rememberSession } from '../stores/session';
import { useWebsocketStore } from '../stores/websocket';
import { formatDateTime, formatDuration, stepLabel } from '../format';
import { deploymentResult, resultBadge } from '../deploymentResult';
import { useNow } from '../useNow';
import Step from './Step.vue';

const route = useRoute();
const deploymentId = computed(() => Number(route.params.id));
const deploymentStore = useDeployments();
const deployment = computed(() => deploymentStore.deployments[deploymentId.value]);
const stepsStore = useSteps();
const serviceStore = useServices();
const websocketStore = useWebsocketStore();
const now = useNow(1000);
const steps = computed(() => stepsStore.getStepsByDeployment(deploymentId.value));
const stepsVisible = computed(() => stepsStore.inventoryComplete[deploymentId.value] || (!loading.value && !error.value));
/** Overall state as far as the loaded deployment and its steps tell; the history list uses the same rule. */
const state = computed(() => {
  if (!deployment.value) return null;
  // Only an inventory this page loaded after the deployment had finished vouches for all steps.
  const complete = verifiedDeploymentId.value === deploymentId.value && !loading.value && !error.value;
  return resultBadge(deploymentResult(!!deployment.value.finished, deployment.value.result, steps.value, complete));
});
const failedSteps = computed(() => steps.value.filter(step => step.state === 'failure'));
const finishedSteps = computed(() => steps.value.filter(step => step.finished).length);
/** The deployment whose steps were loaded completely after it had finished. */
const verifiedDeploymentId = ref<number | null>(null);
const loading = ref(false);
const error = ref('');
let refresh: AbortController | undefined;

async function fetchSteps() {
  const id = deploymentId.value;
  refresh?.abort();
  const controller = new AbortController();
  refresh = controller;
  const isCurrentSession = rememberSession();
  const ownsRefresh = () => !controller.signal.aborted && deploymentId.value === id && isCurrentSession();
  loading.value = true;
  error.value = '';
  verifiedDeploymentId.value = null;
  const finishedBefore = !!deploymentStore.deployments[id]?.finished;
  try {
    await stepsStore.fetchStepsFromDeployment(id, ownsRefresh, controller.signal);
    if (ownsRefresh() && finishedBefore && stepsStore.inventoryComplete[id]) verifiedDeploymentId.value = id;
  } catch {
    if (ownsRefresh()) error.value = 'Could not load deployment steps. Try again.';
  } finally {
    if (ownsRefresh()) loading.value = false;
    if (refresh === controller) refresh = undefined;
  }
}
/**
 * Whether progress scrolls the page to the running step. Pausing keeps the reading position
 * in an earlier step's output; another deployment starts following again.
 */
const followRunningStep = ref(true);
const page = ref<HTMLElement | null>(null);
const scrollTargetId = computed(() => stepsStore.scrollTarget(deploymentId.value)?.id);
function scrollToStep(stepId: number | undefined, block: ScrollLogicalPosition = 'start') {
  if (stepId === undefined) return;
  const element = page.value?.querySelector(`[data-step-id="${stepId}"]`);
  // scrollIntoView moves no focus; reduced motion jumps without animation.
  const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  element?.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth', block });
}
function focusFailedStep(id: number) {
  followRunningStep.value = false;
  page.value?.querySelector<HTMLElement>(`#step-${id}`)?.focus({ preventScroll: true });
  scrollToStep(id);
}
/** Resume at the scroll target, or bring the running step into view while there is none yet. */
function followCurrentStep() {
  if (scrollTargetId.value !== undefined) scrollToStep(scrollTargetId.value);
  else scrollToStep(stepsStore.latestRunningStep(deploymentId.value)?.id, 'nearest');
}
// One page-level watcher after rendering: steps rendered together cause at most one jump.
watch(
  [deploymentId, scrollTargetId, stepsVisible, followRunningStep],
  ([id, target, visible, follow], [previousId, previousTarget, wasVisible, wasFollowing]) => {
    if (!follow) return;
    if (id === previousId && !wasFollowing) followCurrentStep();
    else if (id !== previousId || target !== previousTarget || (visible && !wasVisible)) scrollToStep(target);
  },
  { flush: 'post' },
);
onMounted(() => { if (followRunningStep.value) scrollToStep(scrollTargetId.value); });
/** The deployment record is being loaded: the page opened without it (reload, bookmark) or a new subscription began. */
const recordLoading = ref(false);
const recordError = ref(false);
/** The server confirmed that no such deployment exists. */
const recordMissing = ref(false);
let recordVisit = 0;
async function fetchRecord() {
  const id = deploymentId.value;
  if (!Number.isInteger(id) || id <= 0 || id > POSTGRES_INTEGER_MAX) return;
  const visit = ++recordVisit;
  const isCurrentSession = rememberSession();
  const owns = () => visit === recordVisit && deploymentId.value === id && isCurrentSession();
  recordLoading.value = true;
  recordError.value = false;
  try {
    const exists = await deploymentStore.fetchDeployment(id);
    if (owns()) recordMissing.value = !exists;
  } catch {
    if (owns()) recordError.value = true;
  } finally {
    if (owns()) recordLoading.value = false;
  }
}
watch([deploymentId, () => !!deployment.value?.finished], ([id, finished], [previousId, wasFinished]) => {
  if (id !== previousId) {
    followRunningStep.value = true;
    deploymentStore.displayedDeploymentId = id;
    deploymentStore.pruneHistory();
    recordVisit++;
    recordLoading.value = false;
    recordError.value = false;
    recordMissing.value = false;
    if (!deployment.value) void fetchRecord();
  }
  if (id !== previousId || (finished && !wasFinished)) void fetchSteps();
}, { immediate: true });
// Events are not replayed, and the refresh after an authentication only covers the history window,
// which need not contain this deployment: load it again unless its finish is already known.
watch(() => websocketStore.authentication, status => {
  if (status === 'authenticated' && !deployment.value?.finished) void fetchRecord();
});
onBeforeUnmount(() => {
  refresh?.abort();
  deploymentStore.displayedDeploymentId = null;
  deploymentStore.pruneHistory();
});
</script>

<template>
  <div ref="page">
    <div class="page-head">
      <div>
        <h1>Deployment ID: {{ deploymentId }}</h1>
        <p v-if="deployment" class="sub">
          <router-link :to="{ path: '/deployments', query: { serviceId: deployment.serviceId } }">{{
            serviceStore.services[deployment.serviceId]?.name ?? `service ${deployment.serviceId}`
          }}</router-link>
        </p>
      </div>
      <span v-if="state" class="badge state" :class="state.name">{{ state.label }}</span>
    </div>
    <dl v-if="deployment" class="facts panel">
      <div>
        <dt>Started</dt>
        <dd>{{ formatDateTime(deployment.started) }}</dd>
      </div>
      <div v-if="deployment.finished">
        <dt>Finished</dt>
        <dd>{{ formatDateTime(deployment.finished) }}</dd>
      </div>
      <div>
        <dt>{{ deployment.finished ? 'Took' : 'Running for' }}</dt>
        <dd class="num">{{ formatDuration(deployment.started, deployment.finished ?? new Date(now)) }}</dd>
      </div>
      <div>
        <dt>Started by</dt>
        <dd>{{ deployment.user }} <span class="muted">via {{ deployment.origin }}</span></dd>
      </div>
    </dl>
    <p v-if="recordError && !deployment?.finished" class="notice">Could not load this deployment's details. Refresh to try again.</p>
    <p v-else-if="!deployment && (recordMissing || (!recordLoading && !loading && !error))" class="notice">Deployment not found in loaded history.</p>
    <p v-if="loading" role="status">Loading steps…</p>
    <div v-else-if="error && (deployment || !recordMissing)" role="alert">{{ error }} <button @click="fetchSteps">Retry</button></div>
    <div v-if="stepsVisible && steps.length" class="progress">
      <div class="segments" :class="{ dense: steps.length > 40 }" aria-hidden="true">
        <i v-for="step of steps" :key="step.id" :class="step.state"></i>
      </div>
      <div class="progress-line">
        <p class="muted num">{{ finishedSteps }} of {{ steps.length }} steps finished</p>
        <label v-if="deployment && !deployment.finished" class="follow">
          <input v-model="followRunningStep" type="checkbox" /> Follow the running step
        </label>
      </div>
      <nav v-if="failedSteps.length" class="failures" aria-labelledby="failed-steps-title">
        <h2 id="failed-steps-title">Failed steps</h2>
        <ul>
          <li v-for="step of failedSteps" :key="step.id">
            <a :href="`#step-${step.id}`" @click.prevent="focusFailedStep(step.id)">{{ stepLabel(step) }}</a>
          </li>
        </ul>
      </nav>
    </div>
    <transition-group
      v-if="stepsVisible"
      :key="deploymentId" name="list" tag="div" class="steps"
    >
      <div v-for="step of steps" :key="step.id" class="list-step">
        <step :step="step" :id="`step-${step.id}`" />
      </div>
    </transition-group>
  </div>
</template>
<style scoped>
.state { font-size: 0.875rem; padding: 0.2rem 0.8rem; }

.facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(7.5rem, 1fr));
  gap: 1rem 1.5rem;
  margin: 0 0 1.25rem;
  padding: 1rem 1.25rem;
}
.facts dt { color: var(--muted); font-size: 0.8125rem; }
.facts dd { margin: 0.1rem 0 0; font-weight: 550; overflow-wrap: anywhere; }
.facts dd .muted { font-weight: 400; }

[role="status"], [role="alert"], .notice { margin-bottom: 1.25rem; }
[role="alert"] button { margin-left: 0.6rem; }

/* One segment per step, in the order the steps run. */
.progress { margin-bottom: 1.25rem; }
.segments {
  display: flex;
  gap: 3px;
  margin-bottom: 0.4rem;
  overflow: hidden;
}
/* Too many steps for gaps: one continuous strip. */
.segments.dense { gap: 0; }
.segments.dense i { border-radius: 0; }
.segments i {
  flex: 1;
  min-width: 0;
  height: 0.5rem;
  border-radius: 2px;
  background: var(--line);
  transition: background-color 0.3s;
}
.segments .success { background: var(--ok); }
.segments .failure { background: var(--fail); }
.segments .running {
  background: var(--run-fill);
  animation: pulse 1.6s ease-in-out infinite;
}
.progress p { font-size: 0.875rem; }
.progress-line {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.4rem 1rem;
}
.failures { margin-top: 0.75rem; overflow-wrap: anywhere; }
.failures h2 { font-size: 1rem; }
.failures ul { margin: 0.25rem 0 0; padding-inline-start: 1.5rem; }
.follow {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  margin-bottom: 0;
  font-size: 0.875rem;
  cursor: pointer;
}
/* undo the text field size of the global input rule */
.follow input { width: auto; min-height: 0; margin: 0; }

/* The rail of a step ends at the last one. */
.list-step:last-child :deep(.step::before) { display: none; }

.list-enter-active, .list-leave-active { transition: opacity 0.3s ease, transform 0.3s ease; }
.list-enter-from, .list-leave-to { opacity: 0; transform: translateY(8px); }
</style>
