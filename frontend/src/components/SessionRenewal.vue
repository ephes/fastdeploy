<script setup lang="ts">
import { computed } from 'vue';
import { useAuth } from '../stores/auth';
import { formatRemaining } from '../sessionExpiry';
import { useNow } from '../useNow';

/**
 * Shown shortly before the access token expires (auth.expiresSoon):
 * the remaining time and a password field to extend the session in
 * place, without leaving the page or dropping the live updates.
 */
const authStore = useAuth();
const now = useNow(1000);
const remaining = computed(() => formatRemaining((authStore.expiresAt ?? now.value) - now.value));
const ended = computed(() => authStore.expiresAt !== null && authStore.expiresAt <= now.value);

function renew() {
  void authStore.renewSession();
}
</script>

<template>
  <section class="session-renewal panel" aria-labelledby="session-renewal-title">
    <p id="session-renewal-title" class="notice">
      <template v-if="ended">Your session has ended.</template>
      <template v-else>Your session ends in <strong role="timer">{{ remaining }}</strong>.</template>
      Enter your password to stay signed in.
    </p>
    <form @submit.prevent="renew" :aria-busy="authStore.renewing">
      <!-- lets password managers fill the right account -->
      <input type="text" name="username" autocomplete="username" :value="authStore.sessionUsername" readonly hidden />
      <label for="session-renewal-password" class="sr-only">Password</label>
      <input id="session-renewal-password" name="password" type="password" v-model="authStore.renewPassword"
        autocomplete="current-password" placeholder="Password" required :disabled="authStore.renewing"
        :aria-describedby="authStore.renewErrorMessage ? 'session-renewal-error' : undefined" />
      <button class="primary" type="submit" :disabled="authStore.renewing">
        {{ authStore.renewing ? 'Extending…' : 'Stay signed in' }}
      </button>
    </form>
    <p v-if="authStore.renewErrorMessage" id="session-renewal-error" role="alert" class="error">
      {{ authStore.renewErrorMessage }}
    </p>
  </section>
</template>

<style scoped>
.session-renewal {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 1rem;
  padding: 0.75rem 1rem;
  margin-bottom: 1.25rem;
  border-color: var(--run-fill);
  background: var(--run-soft);
}
.notice { flex: 1 1 16rem; margin: 0; }
.notice strong { font-variant-numeric: tabular-nums; }
form { display: flex; flex: 1 1 18rem; gap: 0.5rem; }
form input[type="password"] { flex: 1 1 auto; min-width: 0; }
.error { flex-basis: 100%; margin: 0; color: var(--fail); }
</style>
