import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { advanceBatch, batchRemote, parseBatch, resumeAfterResults } from '../examples/batch_host.mjs';
import { createStudio } from '../src/server.mjs';
import { Store } from '../src/store.mjs';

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

const manifest = { batchId: 'sample', maxActiveGenerations: 3, requiredOutputs: ['generation', 'evaluation'],
  tasks: ['a', 'b', 'c', 'd'].map(id => ({ id, prompt: 'Scene ' + id })) };

test('the batch checks scope, budgets and task selection before creating projects', () => {
  for (const invalid of [{ taskIds: ['b', 'b'] }, { taskIds: ['unknown'] }, { taskIds: [] },
    { tasks: [manifest.tasks[0], manifest.tasks[0]] }, { maxActiveGenerations: 0 }, { acceptedDeliveries: 5 },
    { batchId: '../x' }, { gpuPeakMiB: { build: -1 } }, { requiredOutputs: ['demonstrations'] }]) {
    assert.throws(() => parseBatch({ ...manifest, ...invalid }));
  }
  const calls = [];
  const run = batchRemote(new Map([['a', { build: 5000, rollout: 7000 }]]), (_, options) => calls.push(options));
  run({ operation: 'submit', projectId: 'a', task: { operation: 'build' } });
  run({ operation: 'rollout', projectId: 'a' });
  run({ operation: 'job', projectId: 'a' });
  run({ operation: 'build', projectId: 'other' });
  assert.deepEqual(calls, [{ executionGpuPeakMiB: 5000 }, { executionGpuPeakMiB: 7000 }, {}, {}]);
});

test('restart keeps accepted and in-flight work, fills only the remaining target and preserves prompts', async () => {
  const projects = [], calls = [], peaks = new Map();
  const post = async (route, data) => {
    if (route === '/api/projects') {
      const project = { id: 'p' + projects.length, ...data, jobs: [], events: [], messages: [] };
      projects.push(project);
      return project;
    }
    const project = projects.find(row => route === '/api/projects/' + row.id + '/chat');
    assert.equal(data.message, project.prompt);
    assert.deepEqual(data.requiredOutputs, manifest.requiredOutputs);
    project.generation = { id: 'g' + project.id, status: 'active', requiredOutputs: data.requiredOutputs };
    calls.push(data.message);
  };
  const batch = parseBatch({ ...manifest, taskIds: ['b', 'a'], gpuPeakMiB: { build: 6000 } });
  await advanceBatch(batch, projects, post, peaks);
  assert.deepEqual(calls, ['Scene a', 'Scene b']);
  assert.deepEqual(peaks.get('p0'), { build: 6000 });
  projects[0].generation.status = 'complete';
  projects[0].delivery = { generationId: 'gp0', accepted: true, artifactRef: 'accepted' };
  const rest = parseBatch({ ...manifest, taskIds: ['c', 'd'], acceptedDeliveries: 3 });
  const result = await advanceBatch(rest, projects, post, new Map());
  assert.deepEqual(calls, ['Scene a', 'Scene b', 'Scene c']);
  assert.equal(result.accepted, 1);
  assert.equal(result.cases[0].delivery, 'accepted');
  await advanceBatch(rest, projects, post, new Map());
  assert.equal(projects.length, 3);
  projects[1].generation.status = 'complete';
  projects[1].delivery = { generationId: 'another', accepted: true };
  const retry = await advanceBatch(rest, projects, post, new Map());
  assert.equal(retry.cases[1].status, 'receipt_unconfirmed');
  assert.equal(retry.accepted, 1);
  assert.equal(calls.at(-1), 'Scene d');
  projects[0].prompt += ' changed';
  await assert.rejects(advanceBatch(rest, projects, post, new Map()), /a/);
});

test('only a new terminal result from a reported job can resume a batch wait', () => {
  const since = '2026-12-04T00:00:00.000Z';
  const job = { id: 'j', generationId: 'g', status: 'completed', endedAt: '2026-12-04T00:10:00.000Z' };
  const waitingSystem = { kind: 'reported', since, jobIds: ['j'] };
  const project = { generation: { id: 'g', status: 'waiting_system', waitingSystem }, jobs: [job] };
  assert.equal(resumeAfterResults(project), true);
  for (const changed of [{ activeTurnId: 't' }, { jobs: [{ ...job, endedAt: since }] },
    { jobs: [{ ...job, generationId: 'old' }] }, { jobs: [job, { status: 'running' }] },
    { jobs: [{ ...job, status: 'cancelled' }] }, { jobs: [] }]) {
    assert.equal(resumeAfterResults({ ...project, ...changed }), false);
  }
  assert.equal(resumeAfterResults({ ...project, jobs: [{ ...job, status: 'cancelled',
    error: 'cancelled before SDK start for GPU readmission' }] }), true);
});

test('unselected work consumes concurrency without satisfying the selected delivery target', async () => {
  const batch = parseBatch({ ...manifest, taskIds: ['c'] });
  const projects = [{ ...batch.tasks[0], id: 'p0', generation: { id: 'g0', status: 'active',
    requiredOutputs: manifest.requiredOutputs } }];
  const calls = [];
  const post = async route => {
    calls.push(route);
    throw new Error('isolated launch failure');
  };
  const result = await advanceBatch(batch, projects, post, new Map());
  assert.deepEqual(calls, ['/api/projects']);
  assert.equal(result.cases[2].status, 'launch_failed');
  assert.equal(result.targetReached, false);
  assert.equal(result.finished, false);
});

test('a saved draft is launched once through Studio and a restart sees the same generation', async t => {
  const root = await mkdtemp(join(tmpdir(), 'studio-batch-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const batch = parseBatch({ ...manifest, maxActiveGenerations: 1 });
  const store = await new Store({ root }).load();
  const draft = await store.create(batch.tasks[0]);
  const studio = await createStudio({ store, port: 0, remote: async () => assert.fail('unexpected simulation'),
    traceSync: async () => ({ saved: true }), bridge: {
      status: () => ({ ready: true }), async start() {}, async close() {},
      async startThread() { return { id: 'thread' }; },
      async turn() { return { id: 'turn', status: 'inProgress' }; },
    } });
  const address = await studio.start();
  try {
    const result = await advanceBatch(batch, store.projects, async (route, data) => {
      const response = await fetch(address + route, { method: 'POST', headers: { 'content-type': 'application/json' },
        body: JSON.stringify(data) });
      const json = await response.json();
      assert.equal(response.status, 200, json.error);
      return json;
    }, new Map());
    assert.equal(result.cases[0].projectId, draft.id);
    assert.equal(result.cases[0].error, undefined);
    assert.equal(result.inFlight, 1);
  } finally { await studio.close(); }
  const restarted = await new Store({ root }).load();
  const result = await advanceBatch(batch, restarted.projects, () => assert.fail('duplicate launch'), new Map());
  assert.equal(restarted.projects.length, 1);
  assert.equal(result.cases[0].generationId, store.projects[0].generation.id);
  assert.equal(result.cases[0].status, 'recovering');
  assert.ok(result.cases.slice(1).every(row => row.status === 'queued'));
});
