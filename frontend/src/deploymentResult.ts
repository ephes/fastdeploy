import type { DeploymentResult, Step } from './typings';

export const DEPLOYMENT_RESULTS: readonly DeploymentResult[] = ['running', 'succeeded', 'failed', 'incomplete'];

export interface ResultBadge {
  /** Badge class: running, success, failure, incomplete or finished. */
  name: string;
  label: string;
}

const BADGES: Record<DeploymentResult, ResultBadge> = {
  running: { name: 'running', label: 'Running' },
  succeeded: { name: 'success', label: 'Succeeded' },
  failed: { name: 'failure', label: 'Failed' },
  incomplete: { name: 'incomplete', label: 'Incomplete' },
};
/** A finished deployment whose result is not known (yet). Never a guessed success. */
const FINISHED: ResultBadge = { name: 'finished', label: 'Finished' };

/**
 * The result of a deployment, by the rule of the backend (`model.deployment_result`).
 *
 * `result` is the one the history endpoint reported for the row; WebSocket events carry none.
 * `steps` are the steps known on this page, and `complete` says that they are all of the
 * deployment's steps, loaded after it had finished. A failed step wins at once, also while the
 * deployment runs. A finished deployment is only judged from a complete inventory or from the
 * reported result; without either it is null (shown as "Finished").
 */
export function deploymentResult(
  finished: boolean,
  result?: DeploymentResult,
  steps: readonly Pick<Step, 'state'>[] = [],
  complete = false,
): DeploymentResult | null {
  if (result === 'failed' || steps.some(step => step.state === 'failure')) return 'failed';
  if (!finished) return 'running';
  if (complete) return steps.length && steps.every(step => step.state === 'success') ? 'succeeded' : 'incomplete';
  return result && result !== 'running' ? result : null;
}

export function resultBadge(result: DeploymentResult | null): ResultBadge {
  return result ? BADGES[result] : FINISHED;
}
