import path from 'node:path';
import { readFile, realpath } from 'node:fs/promises';
import { createHash, randomUUID } from 'node:crypto';
import { readComputeInfo, replayController, readMotionSample, motionStatus, auditRubric } from './remote.mjs';
import { config, validId } from './config.mjs';

const base = process.env.SCENEAGENT_URL || 'http://127.0.0.1:' + config.port;
const [command, id, ...extra] = process.argv.slice(2);
async function request(route, data, method = data === undefined ? 'GET' : 'POST') {
  const response = await fetch(base + route, { method,
    ...(data === undefined ? {} : { headers: { 'content-type': 'application/json' }, body: JSON.stringify(data) }) });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'HTTP ' + response.status);
  return result;
}
function unwrap(value) { return value.structuredContent ?? value; }
async function waitJob(projectId, initial) {
  let value = initial, last = '', generationId = initial.generationId;
  while (value.jobId && !['completed','failed','cancelled'].includes(value.status)) {
    generationId ??= (await request('/api/projects/' + encodeURIComponent(projectId))).generation.id;
    value = unwrap(await request('/api/tools/job', { projectId, generationId,
      jobId: value.jobId, action: 'wait', cursor: value.cursor || 0, waitMs: 30000, knownReceipt:value.receiptDigest }));
    const marker = JSON.stringify([value.status, value.cursor]);
    if (marker !== last) {
      console.log(JSON.stringify({ type: 'progress', jobId: value.jobId, status: value.status, events: value.events || [] }));
      last = marker;
    }
  }
  if (['failed','cancelled'].includes(value.status)) throw new Error(value.error || value.status);
  return value;
}
try {
  let result;
  if (command === 'replay' || command === 'motion-probe') {
    const paths = [...extra];
    let episode = paths.shift(), revision, taskId, robotSetupRef;
    if (episode === '--revision') {
      episode = undefined;
      revision = paths.shift();
      if (paths.shift() !== '--task') throw new Error('按冻结版本试跑须指定 --task 任务ID。');
      taskId = paths.shift();
      if (paths[0] === '--robot-setup-ref') [, robotSetupRef] = paths.splice(0, 2);
    }
    let cycles;
    if (command === 'motion-probe' && paths[0] === '--cycles') {
      cycles = Number(paths[1]);
      if (!Number.isSafeInteger(cycles) || cycles < 1) throw new Error('控制周期数必须是正整数。');
      paths.splice(0, 2);
    }
    let behavior;
    if (paths.length) {
      const folder = path.dirname(path.resolve(paths[0]));
      const names = paths.map(file => path.relative(folder, path.resolve(file)).split(path.sep).join('/'));
      if (names.some(name => name.startsWith('../'))) throw new Error('辅助源文件应位于入口目录或其子目录。');
      if (new Set(names).size !== names.length) throw new Error('行为源文件名不能重复。');
      const sourceFiles = Object.fromEntries(await Promise.all(paths.map(async (file, i) => [names[i], await readFile(file, 'utf8')])));
      const sourceDigests = Object.fromEntries(names.map(name => [name, createHash('sha256').update(sourceFiles[name]).digest('hex')]));
      behavior = { sourceRef: names[0], helperRefs: names.slice(1), sourceFiles, sourceDigests };
    }
    const trialId = command === 'motion-probe' ? 'trial-' + randomUUID() : undefined;
    if (trialId) console.error(JSON.stringify({ type: 'motion_probe_requested', projectId: id, trialId }));
    result = await replayController(id, episode, behavior, { mode: trialId ? 'motion' : 'replay', cycles, trialId, revision, taskId, robotSetupRef });
    if (command === 'motion-probe' && ['failed','interrupted'].includes(result.status)) process.exitCode = 1;
  } else if (command === 'rubric-audit') {
    const [episode, ...paths] = extra;
    if (!validId(id) || !validId(episode)) throw new Error('请选择项目及已发布回合。');
    let candidateRubric = null;
    if (paths.length) {
      const folder = path.dirname(path.resolve(paths[0]));
      const names = paths.map(file => path.relative(folder, path.resolve(file)).split(path.sep).join('/'));
      if (names.some(name => !name || name === '..' || name.startsWith('../'))) throw new Error('辅助源文件应位于入口目录或其子目录。');
      if (new Set(names).size !== names.length) throw new Error('评分源文件名不能重复。');
      const actualFolder = await realpath(folder);
      const actualPaths = await Promise.all(paths.map(file => realpath(file)));
      if (actualPaths.some(file => {
        const relative = path.relative(actualFolder, file);
        return !relative || relative === '..' || relative.startsWith('..' + path.sep) || path.isAbsolute(relative);
      })) throw new Error('辅助源文件应位于入口目录或其子目录。');
      if (new Set(actualPaths).size !== actualPaths.length) throw new Error('评分源文件名不能重复。');
      const sourceFiles = Object.fromEntries(await Promise.all(actualPaths.map(async (file, i) => [names[i], await readFile(file, 'utf8')])));
      const sourceDigests = Object.fromEntries(names.map(name => [name, createHash('sha256').update(sourceFiles[name]).digest('hex')]));
      candidateRubric = { sourceRef: names[0], helperRefs: names.slice(1), sourceFiles, sourceDigests };
    }
    result = await auditRubric(id, episode, candidateRubric);
  } else if (command === 'compute-info') {
    if (extra.length > 1) throw new Error('用法：compute-info [工程ID 作业ID]');
    result = await readComputeInfo(id,extra[0]);
  } else if (command === 'motion-status') {
    result = await motionStatus(id, extra[0]);
  } else if (command === 'motion-sample') {
    const [trialId, cycle] = extra;
    result = await readMotionSample(id, trialId, cycle === undefined ? undefined : Number(cycle));
  } else if (command === 'health') result = await request('/api/health');
  else if (command === 'assets') result = await request('/api/assets?q=' + encodeURIComponent(id || ''));
  else if (command === 'inspect' && id) result = await request('/api/projects/' + encodeURIComponent(id));
  else if (command === 'tool' && id) {
    const input = JSON.parse(extra.join(' ') || '{}');
    result = await request('/api/tools/' + encodeURIComponent(id), input);
  } else if (command === 'generate' && id) {
    const input = JSON.parse(extra.join(' ') || '{}');
    result = await request('/api/projects/' + encodeURIComponent(id) + '/chat', { ...input, mode: 'generate' });
  } else if (command === 'rollout' && id && !extra.includes('--record')) {
    const project = await request('/api/projects/' + encodeURIComponent(id));
    const revision = project.latestBuild?.revision;
    const options = [...extra];
    let cycles;
    const index = options.indexOf('--cycles');
    if (index >= 0) {
      cycles = Number(options.splice(index, 2)[1]);
      if (!Number.isSafeInteger(cycles) || cycles < 1) throw new Error('控制周期数必须是正整数。');
    }
    const available = project.latestBuild?.tasks?.map(task => task.id) ?? [];
    const tasks = options.length ? options : available;
    if (!revision || !tasks.length || tasks.some(task => !available.includes(task))) throw new Error('请选择当前冻结版本中的机器人任务。');
    const trials = [];
    for (const taskId of tasks) {
      const source = [...(project.jobs ?? [])].reverse().filter(job => job.kind === 'rollout' && job.status === 'completed').map(job => job.result)
        .flatMap(result => result?.episodes ?? (result ? [result] : []))
        .find(row => row.revision === revision && row.taskId === taskId && row.episode);
      const trialId = 'trial-' + randomUUID();
      console.error(JSON.stringify({ type: 'motion_probe_requested', projectId: id, taskId, trialId }));
      const row = await replayController(id, source?.episode, undefined, { mode: 'motion', trialId, cycles,
        revision: source ? undefined : revision, taskId });
      trials.push(row);
      if (['failed','interrupted'].includes(row.status)) process.exitCode = 1;
    }
    result = trials.length === 1 ? trials[0] : trials;
  } else if (['build','rollout'].includes(command) && id) {
    const taskIds = extra.filter(value => value !== '--record');
    const input = command === 'rollout' && taskIds.length ? { taskIds } : {};
    const started = await request('/api/projects/' + encodeURIComponent(id) + '/' + command, input);
    console.log(JSON.stringify({ type: 'started', ...started }));
    result = await waitJob(id, started);
  } else {
    console.log('用法：motion-sample 项目ID 诊断ID [控制周期] | motion-probe 项目ID 回合ID [--cycles 控制周期数] [专家程序 辅助文件...] | replay 项目ID 回合ID [专家程序 辅助文件...] | rubric-audit 项目ID 回合ID [评分程序 辅助文件...] | health | assets 关键词 | inspect 项目ID | generate 项目ID JSON参数 | build 项目ID | rollout 项目ID [任务ID] [--record] | tool 工具名 JSON参数');
    process.exitCode = 1;
  }
  if (result !== undefined) console.log(JSON.stringify({ type: 'result', result }));
} catch (error) {
  console.error(JSON.stringify({ type: 'error', error: error.message.includes('fetch failed') ? '本地工作台未启动，请先运行 npm start。' : error.message }));
  process.exitCode = 1;
}
