import { readFile, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { setTimeout as wait } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { z } from 'zod';
import { configuration, validId } from '../src/config.mjs';
import { executeRemote } from '../src/remote.mjs';
import { createStudio, publicProject } from '../src/server.mjs';
import { requiredOutputs } from '../src/store.mjs';

// Existing callers can supply one peak per project. A batch can instead supply measured peaks per operation.
export function batchRemote(peakByProject, execute = executeRemote) {
  return (payload, options = {}) => {
    const budget = peakByProject.get(payload.projectId);
    const operation = payload.operation === 'submit' ? payload.task?.operation : payload.operation;
    const peak = typeof budget === 'number' ? budget : budget?.[operation];
    return execute(payload, peak === undefined ? options : { executionGpuPeakMiB: peak, ...options });
  };
}

const id = z.string().refine(validId);
const positive = z.int().positive();
const manifest = z.strictObject({
  batchId: id,
  tasks: z.array(z.strictObject({ id, title: z.string().trim().min(1).optional(),
    prompt: z.string().max(50000).refine(text => text.trim().length > 0) })).min(1),
  taskIds: z.array(id).min(1).optional(),
  maxActiveGenerations: positive,
  acceptedDeliveries: positive.optional(),
  requiredOutputs: z.array(z.string()).optional(),
  gpuPeakMiB: z.strictObject({ prepare: positive, build: positive, observe: positive,
    rollout: positive, consume: positive }).partial().optional(),
});

export function parseBatch(input) {
  const batch = manifest.parse(input);
  const ids = new Set(batch.tasks.map(task => task.id));
  const selected = new Set(batch.taskIds ?? ids);
  if (ids.size !== batch.tasks.length || selected.size !== (batch.taskIds ?? batch.tasks).length
      || [...selected].some(key => !ids.has(key))) throw new Error('任务编号重复或不存在。');
  if (batch.acceptedDeliveries > ids.size) throw new Error('交付目标超过清单任务数。');
  batch.requiredOutputs = requiredOutputs(batch.requiredOutputs);
  if (batch.requiredOutputs.length === 1) throw new Error('单独采集机器人数据需要已有环境，请在原工程中启动。');
  for (const task of batch.tasks) {
    task.name = '[' + batch.batchId + '/' + task.id + ']' + (task.title ? ' ' + task.title : '');
    if (task.name.length > 120) throw new Error('工程名称超过 120 字 ' + task.id);
    task.selected = selected.has(task.id);
  }
  return batch;
}

const terminal = new Set(['complete', 'failed', 'cancelled']);
const jobTerminal = new Set(['completed', 'failed', 'cancelled', 'interrupted']);

export function resumeAfterResults(project) {
  const generation = project.generation;
  const report = generation?.waitingSystem;
  if (generation?.status !== 'waiting_system' || report?.kind !== 'reported' || !report.jobIds?.length
      || project.activeTurnId || generation.pendingContinuation || project.jobs.some(job => !jobTerminal.has(job.status))) {
    return false;
  }
  const jobs = report.jobIds.map(key => project.jobs.find(job => job.id === key && job.generationId === generation.id));
  return jobs.every(Boolean) && jobs.some(job => Date.parse(job.endedAt) > Date.parse(report.since)
    && (job.status === 'completed' || job.status === 'failed'
      || job.status === 'cancelled' && job.error === 'cancelled before SDK start for GPU readmission'));
}

// Reconstruct from Studio's durable projects on each pass. The exported summary is never a recovery input.
function bindProjects(batch, projects, peaks) {
  const byTask = new Map();
  const prefix = '[' + batch.batchId + '/';
  for (const project of projects) {
    if (!project.name.startsWith(prefix)) continue;
    const key = project.name.slice(prefix.length).split(']')[0];
    const task = batch.tasks.find(item => item.id === key);
    if (!task || byTask.has(key) || project.name !== task.name || project.prompt !== task.prompt
        || project.generation && (project.generation.videoOnly
          || JSON.stringify(project.generation.requiredOutputs) !== JSON.stringify(batch.requiredOutputs))) {
      throw new Error('已保存的工程与批次清单不一致，请核对任务 ' + key);
    }
    byTask.set(key, project);
    peaks.set(project.id, batch.gpuPeakMiB);
  }
  return byTask;
}

export async function advanceBatch(batch, projects, post, peaks, errors = new Map()) {
  const bound = bindProjects(batch, projects, peaks);
  const target = batch.acceptedDeliveries ?? batch.tasks.filter(task => task.selected).length;
  const summary = () => {
    const cases = batch.tasks.map(task => {
      const project = bound.get(task.id);
      const generation = project?.generation;
      const receipt = generation?.status === 'complete' ? publicProject(project).delivery : null;
      let status = generation?.status ?? (errors.has(task.id) ? 'launch_failed' : 'queued');
      if (status === 'complete' && !receipt?.accepted) status = 'receipt_unconfirmed';
      return { id: task.id, selected: task.selected, projectId: project?.id, generationId: generation?.id, status,
        revision: receipt?.revision ?? project?.latestBuild?.revision, delivery: receipt?.artifactRef,
        consumerReceipt: receipt?.consumerArtifactRef, waitingSystem: generation?.waitingSystem,
        error: errors.get(task.id) ?? generation?.terminalReason };
    });
    const countsTowardTarget = row => batch.acceptedDeliveries !== undefined || row.selected;
    const accepted = cases.filter(row => row.status === 'complete' && countsTowardTarget(row)).length;
    const active = cases.filter(row => row.generationId && row.status !== 'receipt_unconfirmed' && !terminal.has(row.status));
    const inFlight = active.length;
    const reserved = active.filter(countsTowardTarget).length;
    const targetReached = accepted >= target;
    const finished = !inFlight && ![...bound.values()].some(project => project.activeTurnId)
      && (targetReached || !cases.some(row => row.selected && row.status === 'queued'));
    return { batchId: batch.batchId, target, accepted, inFlight, reserved, targetReached, finished, cases };
  };

  const current = summary();
  const slots = Math.max(0, Math.min(batch.maxActiveGenerations - current.inFlight,
    target - current.accepted - current.reserved));
  const next = current.cases.filter(row => row.selected && row.status === 'queued').slice(0, slots);
  await Promise.all(batch.tasks.filter(task => task.selected).map(async task => {
    let project = bound.get(task.id);
    try {
      if (project && resumeAfterResults(project)) {
        await post('/api/projects/' + project.id + '/resume', { generationId: project.generation.id });
      } else if (next.some(row => row.id === task.id)) {
        if (!project) {
          const created = await post('/api/projects', { name: task.name, prompt: task.prompt });
          project = projects.find(row => row.id === created.id);
          bound.set(task.id, project);
          peaks.set(project.id, batch.gpuPeakMiB);
        }
        await post('/api/projects/' + project.id + '/chat', { message: task.prompt,
          mode: 'generate', requiredOutputs: batch.requiredOutputs, timeBudgetMs: null });
      } else return;
      errors.delete(task.id);
    } catch (error) {
      errors.set(task.id, error.message);
    }
  }));
  return summary();
}

async function main() {
  const { positionals, values } = parseArgs({ allowPositionals: true,
    options: { check: { type: 'boolean' }, config: { type: 'string' } } });
  if (positionals.length !== 1) throw new Error('用法：npm run batch -- 清单.json [--check] [--config 配置.json]');
  if (values.config !== undefined && path.resolve(values.config) !== configuration.file)
    throw new Error('请用 --config 文件路径 指定配置文件，选项和路径之间留空格。');
  const batch = parseBatch(JSON.parse(await readFile(positionals[0], 'utf8')));
  if (values.check) {
    console.log(JSON.stringify({ batchId: batch.batchId, selected: batch.tasks.filter(t => t.selected).map(t => t.id),
      requiredOutputs: batch.requiredOutputs, acceptedDeliveries: batch.acceptedDeliveries, gpuPeakMiB: batch.gpuPeakMiB }));
    return;
  }
  if (!configuration.configured) throw new Error(configuration.diagnostics.join(' '));
  process.env.SCENEAGENT_CONFIG = configuration.file;
  const peaks = new Map(), errors = new Map();
  const studio = await createStudio({ remote: batchRemote(peaks) });
  const controller = new AbortController();
  for (const signal of ['SIGTERM', 'SIGINT']) process.once(signal, () => controller.abort());
  try {
    if (!studio.host) throw new Error('工作区与当前计算配置不匹配。');
    const { store } = studio;
    bindProjects(batch, store.projects, peaks);
    const address = await studio.start();
    const file = path.join(store.stateDir, 'batch-' + batch.batchId + '.json');
    console.log(JSON.stringify({ address, file }));
    await studio.codex.start();
    async function post(route, data) {
      const response = await fetch(address + route, { method: 'POST', headers: { 'content-type': 'application/json' },
        body: JSON.stringify(data), signal: controller.signal });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'HTTP ' + response.status);
      return result;
    }
    let previous;
    while (!controller.signal.aborted) {
      const result = await advanceBatch(batch, store.projects, post, peaks, errors);
      const snapshot = JSON.stringify(result, null, 2);
      if (snapshot !== previous) {
        await writeFile(file + '.tmp', snapshot + '\n');
        await rename(file + '.tmp', file);
        console.log(JSON.stringify(result));
        previous = snapshot;
      }
      if (result.finished) {
        if (!result.targetReached) process.exitCode = 1;
        return;
      }
      await wait(15000, undefined, { signal: controller.signal });
    }
  } catch (error) {
    if (!controller.signal.aborted) throw error;
  } finally {
    await studio.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => { console.error(error.message); process.exitCode = 1; });
}
