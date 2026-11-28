import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

test('manual rollout requires an explicit recording request to post a formal episode', async t => {
  const calls = [];
  const server = http.createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    calls.push([request.method, request.url, Buffer.concat(chunks).toString()]);
    response.setHeader('content-type', 'application/json');
    response.end(JSON.stringify(request.method === 'GET' ? { latestBuild: null } : { status: 'completed' }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  const cli = fileURLToPath(new URL('../src/cli.mjs', import.meta.url));
  const run = args => promisify(execFile)(process.execPath, [cli, 'rollout', 'p_test', ...args],
    { env: { ...process.env, SCENEAGENT_URL: 'http://127.0.0.1:' + server.address().port } });
  await assert.rejects(run([]));
  await run(['task', '--record']);
  assert.deepEqual(calls, [
    ['GET', '/api/projects/p_test', ''],
    ['POST', '/api/projects/p_test/rollout', '{"taskIds":["task"]}'],
  ]);
});
