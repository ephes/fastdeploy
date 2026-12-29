<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { useAuth } from '../stores/auth';
import { useSettings } from '../stores/config';
import { useServices } from '../stores/service';
import { rememberSession } from '../stores/session';

const route = useRoute();
const serviceStore = useServices();
serviceStore.serviceTokenErrorMessage = "";
const serviceId = computed(() => Number(route.params.id));
const service = computed(() => serviceStore.services[serviceId.value]);
const origin = ref('');
const expirationInDays = ref<number | string>(7);
const lifetimeInvalid = ref(false);
const settings = useSettings();
const auth = useAuth();
// Only a hint from GET /users/me, as on the Services page: while it is unknown the server decides.
const notAdmin = computed(() => auth.isAdmin === false);
const maxDays = ref<number | null>(null);
const policyError = ref(false);
const policyRetry = ref(0);
watch([() => settings.api, policyRetry], async (_, __, onCleanup) => {
  const request = new AbortController();
  onCleanup(() => request.abort());
  maxDays.value = null;
  policyError.value = false;
  try {
    const maximum = await settings.fetchServiceTokenMaxDays(request.signal);
    if (request.signal.aborted) return;
    expirationInDays.value = Math.min(7, maximum);
    lifetimeInvalid.value = false;
    maxDays.value = maximum;
  } catch {
    if (!request.signal.aborted) policyError.value = true;
  }
}, { immediate: true });
const serviceToken = ref<string | null>(null);
const tokenError = ref('');
const pending = ref(false);
let generation = 0;

watch([serviceId, () => service.value?.id, () => service.value?.name], () => {
  generation++;
  serviceStore.serviceTokenErrorMessage = "";
  serviceToken.value = null;
  tokenError.value = '';
  lifetimeInvalid.value = false;
  origin.value = '';
  pending.value = false;
}, { flush: 'sync' });

const retryButton = ref<HTMLButtonElement | null>(null);

async function retryServices() {
  if (serviceStore.servicesLoading) return;
  const outcome = await serviceStore.fetchServices();
  if (outcome !== 'failed') return;
  await nextTick();
  // The button leaves the page during the request; after another failure give
  // it focus back unless focus moved elsewhere meanwhile.
  const active = document.activeElement;
  if (!active || active === document.body) retryButton.value?.focus();
}

async function getServiceToken() {
  if (!service.value || pending.value || maxDays.value === null) return;
  const days = expirationInDays.value;
  if (typeof days !== 'number' || !Number.isInteger(days) || days < 1 || days > maxDays.value) {
    lifetimeInvalid.value = true;
    return;
  }
  lifetimeInvalid.value = false;
  const current = ++generation;
  const isCurrentSession = rememberSession();
  const name = service.value.name;
  pending.value = true;
  serviceToken.value = null;
  tokenError.value = '';
  try {
    const result = await serviceStore.fetchServiceToken(name, origin.value, days, message => {
      if (current === generation && isCurrentSession()) tokenError.value = message;
    });
    if (current !== generation || !isCurrentSession()) return;
    serviceToken.value = result;
    if (!result && !tokenError.value) tokenError.value = 'Could not issue a service token. Check the connection, your permissions and inputs, then retry.';
  } catch {
    if (current === generation && isCurrentSession()) tokenError.value = 'Could not issue a service token. Try again.';
  } finally {
    if (current === generation) pending.value = false;
  }
}
</script>

<template>
  <div class="service-detail">
    <div class="page-head">
      <div>
        <h1>{{ service && !serviceStore.servicesLoading ? service.name : `Service ${serviceId}` }}</h1>
        <p v-if="service && !serviceStore.servicesLoading" class="sub">
          Service {{ serviceId }}.
          <router-link :to="{ path: '/deployments', query: { serviceId: service.id } }">Deployment history</router-link>
        </p>
      </div>
    </div>
    <div v-if="serviceStore.servicesError">
      <p role="alert">
        {{ serviceStore.servicesError }}
        <span v-if="service">Showing the last known service details.</span>
      </p>
      <button ref="retryButton" type="button" @click="retryServices">Retry services</button>
    </div>
    <p v-if="serviceStore.servicesLoading" role="status">Loading service…</p>
    <div v-else-if="service" class="panel token">
      <h2>Service token</h2>
      <p class="muted intro">
        With a service token another system, for example a CI job, can start deployments of this service.
      </p>
      <p v-if="notAdmin" class="notice admin-hint" role="note">Only administrators can issue service tokens.</p>
      <p v-if="tokenError" role="alert">{{ tokenError }}</p>
      <div v-if="policyError">
        <p role="alert">Could not load the service token lifetime limit.</p>
        <button type="button" @click="policyRetry++">Retry token policy</button>
      </div>
      <p v-else-if="maxDays === null" role="status">Loading service token policy…</p>
      <form v-else class="fields" @submit.prevent="getServiceToken">
        <div class="field origin">
          <label for="token-origin">Origin</label>
          <input id="token-origin" v-model="origin" placeholder="github" autocomplete="off" autocapitalize="off" spellcheck="false" />
        </div>
        <div class="field days">
          <label for="token-days">Expiration in days</label>
          <input id="token-days" v-model="expirationInDays" type="number" required min="1" :max="maxDays" step="1"
            :aria-invalid="lifetimeInvalid || undefined" :aria-describedby="lifetimeInvalid ? 'token-days-error' : undefined"
            @invalid="lifetimeInvalid = true" @input="lifetimeInvalid = false" />
          <p v-if="lifetimeInvalid" id="token-days-error" class="field-error" role="alert">
            Enter a whole number from 1 to {{ maxDays }}.
          </p>
        </div>
        <button type="submit" class="primary" :disabled="pending || notAdmin">{{ pending ? 'Issuing token…' : 'Get Service Token' }}</button>
      </form>
      <div v-if="serviceToken" class="issued">
        <h3>Service Token</h3>
        <pre>{{ serviceToken }}</pre>
        <p class="muted hint">Copy it now. It disappears when you leave this page.</p>
      </div>
    </div>
    <p v-else-if="!serviceStore.servicesError" class="notice">Service not found.</p>
  </div>
</template>
<style scoped>
.token {
  max-width: 44rem;
  padding: 1.25rem;
}
.intro { margin: 0.2rem 0 1.1rem; max-width: 60ch; }
.token [role="alert"], .admin-hint { margin-bottom: 1rem; }
.fields {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 1rem;
}
.field.origin { flex: 1 1 14rem; }
.field.days { flex: 0 1 10rem; }
.fields button { min-height: 2.5rem; }
.token .field-error { margin: 0.25rem 0 0; color: var(--fail); font-size: 0.875rem; }

.issued {
  margin-top: 1.25rem;
  padding-top: 1.1rem;
  border-top: 1px solid var(--line);
}
.issued h3 { font-size: 0.875rem; font-weight: 550; margin-bottom: 0.3rem; }
.issued pre {
  margin: 0;
  padding: 0.75rem 0.9rem;
  border: 1px solid var(--line);
  border-radius: var(--radius-control);
  background: var(--surface-sunk);
  font-family: var(--font-mono);
  font-size: 0.8125rem;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  /* one click selects the whole token */
  user-select: all;
  -webkit-user-select: all;
}
.hint { margin-top: 0.4rem; font-size: 0.875rem; }

@media (max-width: 34rem) {
  .field.days { flex-basis: 100%; }
  .fields button { width: 100%; }
}
</style>
