import assert from 'node:assert/strict';
import test from 'node:test';
import { batchRemote } from '../examples/batch_host.mjs';

test('a batch host preserves automatic selection, explicit pins and caller budgets', async () => {
  const calls = [];
  const run = batchRemote(new Map([['example', 8000]]), (payload, options) => {
    calls.push({ payload, options });
    return Promise.resolve('accepted');
  });
  const request = { projectId: 'example', task: { operation: 'rollout' } };
  assert.equal(await run(request), 'accepted');
  assert.deepEqual(calls[0], { payload: request, options: { executionGpuPeakMiB: 8000 } });
  const pin = { index: 0, uuid: 'GPU-00000000-0000-0000-0000-000000000001' };
  await run(request, { executionDevice: pin, executionGpuPeakMiB: 9000 });
  assert.deepEqual(calls[1].options, { executionGpuPeakMiB: 9000, executionDevice: pin });
  await run({ ...request, projectId: 'other' });
  assert.deepEqual(calls[2].options, {});
});
