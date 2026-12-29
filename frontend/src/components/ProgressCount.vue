<script setup lang="ts">
import { computed, ComputedRef } from 'vue';
import { useDeployments } from '../stores/deployment';
import { useSteps } from '../stores/step';
import { ServiceWithId, DeploymentById } from '../typings';
import { formatRelative, formatDateTime } from '../format';
import { useNow } from '../useNow';

const props = defineProps<{ service: ServiceWithId }>();

const deploymentStore = useDeployments();
const stepsStore = useSteps();
const now = useNow(30_000);
const activeDeployments: ComputedRef<DeploymentById> = computed(() => {
  return deploymentStore.getActiveDeploymentsByService(props.service.id);
});
const hasActive = computed(() => {
  for (const _id in activeDeployments.value) return true;
  return false;
});
const lastFinished = computed(() => deploymentStore.serviceProgress.lastFinished.get(props.service.id));

/** Finished and total steps; null while live events may have delivered only some of them. */
function counted(deploymentId: number): [number, number] | null {
  return stepsStore.inventoryComplete[deploymentId] ? deploymentStore.getFinishedVsAllSteps(deploymentId) : null;
}

function percent([finished, all]: [number, number]): number {
  return all > 0 ? Math.round((finished / all) * 100) : 0;
}
</script>

<template>
  <div v-for="(deployment, deploymentId) of activeDeployments" :key="deploymentId" class="run">
    <span class="badge running">Running</span>
    <span class="meter" role="progressbar" aria-valuemin="0" aria-valuemax="100"
      :aria-valuenow="percent(counted(deployment.id) ?? [0, 0])"
      :aria-label="`Progress of deployment ${deployment.id}`">
      <span :style="{ width: percent(counted(deployment.id) ?? [0, 0]) + '%' }"></span>
    </span>
    <span v-if="counted(deployment.id)" class="count num">
      {{ counted(deployment.id)![0] }} of
      {{ counted(deployment.id)![1] }} steps
    </span>
    <router-link
      :to="{ name: 'deployment-detail', params: { id: deployment.id } }"
      :aria-label="`Watch deployment ${deployment.id} live`"
    >Watch live</router-link>
  </div>
  <div v-if="!hasActive && lastFinished" class="last muted">
    Last deployment
    <router-link :to="{ name: 'deployment-detail', params: { id: lastFinished.id } }" class="num">#{{ lastFinished.id }}</router-link>
    finished
    <span :title="formatDateTime(lastFinished.finished)">{{ formatRelative(lastFinished.finished, now) }}</span>
  </div>
</template>
<style scoped>
.run {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem 0.75rem;
}
.run + .run { margin-top: 0.4rem; }
.meter {
  flex: 1 1 5rem;
  min-width: 4rem;
  max-width: 12rem;
  height: 0.4rem;
  border-radius: 999px;
  background: var(--line);
  overflow: hidden;
}
.meter > span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--run-fill);
  transition: width 0.4s ease;
}
.count { color: var(--muted); font-size: 0.875rem; white-space: nowrap; }
.last { font-size: 0.875rem; }
</style>
