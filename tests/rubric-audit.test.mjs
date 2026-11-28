import test from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';
import { auditRubric } from '../src/remote.mjs';

const run = promisify(execFile);
const root = fileURLToPath(new URL('../', import.meta.url));
const cli = fileURLToPath(new URL('../src/cli.mjs', import.meta.url));

// SYSTEM_VERIFICATION_ONLY: use the real transaction writer/reader and pure facts protocol.
const fixture = `
from dataclasses import asdict
import hashlib
import inspect
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch
from runtime import records, worker
from runtime.scene import Task
from setup.rubric_audit import audit_episode
from tests.test_native_records import IO, COMMAND, observation

source = '''from helper import qualifies

def evaluate(task, facts, state):
    cycle = facts.get('cycleId', -1)
    assert task.id == 'task' and task.parameters['threshold'] == 12
    assert bool(facts.get('runtimeContext')) == task.parameters['expect_context']
    assert cycle == (-1 if state is None else state['cycle']+1)
    success = qualifies(cycle, task.parameters['threshold'])
    return {'state': {'cycle': cycle}, 'result': {
        'success': success, 'terminated': success, 'reward': int(success),
        'details': {'placed': cycle >= 0, 'aligned': cycle >= 0, 'quiet': success,
                    'error': float(20-cycle), 'nested': {'key': cycle}}}}
'''
helper = 'def qualifies(cycle, threshold): return cycle >= threshold\\n'
files = {'rubrics.py': source, 'helper.py': helper}
candidate = {'sourceRef': 'rubrics.py', 'helperRefs': ['helper.py'], 'sourceFiles': files,
             'sourceDigests': {name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}}

def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()

def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))

def publish(root, job, manifest_path, manifest, episodes=None):
    ref = str(manifest_path.relative_to(root))
    write(manifest_path, {**manifest, 'publicationJobId': job, 'artifacts': {**manifest.get('artifacts', {}), 'manifest': ref}})
    write(root/'jobs'/job/'status.json', {'jobId': job, 'state': 'completed'})
    write(root/'jobs'/job/'result.json', {'projectId': 'project', 'revision': 'revision', 'episodes': episodes or [],
        'publicationArtifactDigests': {ref: digest(manifest_path)}})

class Original:
    descriptor = {'sourceRef': 'rubrics.py', 'sourceDigest': 'a'*64, 'helperDigests': {}}
    def preview(self, phase, facts):
        cycle = facts.get('cycleId', -1)
        return {'state': {'cycle': cycle}, 'result': {'success': False, 'terminated': cycle == 19,
            'reward': 0, 'details': {'placed': cycle >= 0, 'aligned': cycle >= 0, 'quiet': False,
                                     'error': float(20-cycle), 'nested': {'key': cycle}}}}
    def accept(self, staged): pass

with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary).resolve()
    project = root/'projects/project'
    episode = project/'episodes/episode'
    with_context = sys.argv[1] == 'candidate' and 'rubric_context' in inspect.signature(records.Recorder).parameters
    task = Task('task', parameters={'threshold': 12, 'expect_context': with_context})
    runtime_files = sorted(p for p in Path(records.__file__).parent.iterdir()
                           if p.suffix == '.py' or p.name == 'motion-dependencies.json')
    checksum = hashlib.sha256()
    for path in runtime_files:
        checksum.update(path.name.encode())
        checksum.update(path.read_bytes())
    runtime_ref = 'runtime/'+checksum.hexdigest()
    frozen = root/runtime_ref/'runtime'
    frozen.mkdir(parents=True)
    for path in runtime_files:
        shutil.copyfile(path, frozen/path.name)
    publish(root, 'build-job', project/'revisions/revision/manifest.json',
        {'projectId': 'project', 'revision': 'revision', 'tasks': [asdict(task)], 'runtimeSnapshotRef': runtime_ref})
    options = {'rubric_context': {'schema': 'sceneagent-rubric-context-v1', 'contactActorPaths': {},
        'agentRobots': [], 'agentActorPaths': [], 'hasInstalledAgent': True}} if with_context else {}
    recorder = records.Recorder(episode, io=IO, **options)
    recorder.begin({'observation': observation(0), 'truth': observation(0, truth=True)}, Original())
    for cycle in range(20):
        start, end = cycle/50, (cycle+1)/50
        recorder.commit(observation(start), COMMAND, COMMAND, observation(end), 10,
            truth_before=observation(start, truth=True), truth_after=observation(end, truth=True))
    recorder.close('completed')
    with (episode/'transitions.jsonl').open('ab') as stream:
        stream.write(b'uncommitted tail\\n')
    artifacts = {key: str((episode/name).relative_to(root)) for key, name in
                 [('records','records.json'), ('transitions','transitions.jsonl')]}
    publish(root, 'episode-job', episode/'manifest.json', {'projectId': 'project', 'revision': 'revision',
        'episodeId': 'episode', 'taskId': 'task', 'artifacts': artifacts,
        'artifactDigests': {key: digest(root/ref) for key, ref in artifacts.items()}},
        [{'episode':'episode','taskId':'task'}])
    def snapshot():
        return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob('*') if p.is_file()}
    before = snapshot()
    report = audit_episode(root, 'project', 'episode')
    assert snapshot() == before
    if sys.argv[1] == 'original':
        script = Path('setup/rubric_audit.py').read_text()
        isolated = subprocess.run([sys.executable, '-I', '-B', '-c', script], check=True, capture_output=True,
            input=json.dumps({'root': str(root), 'projectId': 'project', 'episodeId': 'episode'}), text=True)
        assert json.loads(isolated.stdout) == report
        assert snapshot() == before
    if sys.argv[1] == 'candidate':
        # Match tests/test_generated_rubrics.py: exercise the actual RubricSession RPC locally.
        command = [sys.executable, '-B', '-c', 'from runtime.worker import rubric_entry; rubric_entry()']
        with patch.object(worker, 'controller_command', return_value=command):
            report = audit_episode(root, 'project', 'episode', candidate)
            continued = source.replace("'terminated': success", "'terminated': False")
            full = {**candidate, 'sourceFiles': {**files, 'rubrics.py': continued},
                    'sourceDigests': {**candidate['sourceDigests'], 'rubrics.py': hashlib.sha256(continued.encode()).hexdigest()}}
            comparison = audit_episode(root, 'project', 'episode', full)['candidateComparison']
            assert comparison['candidateSuccess'] is True and comparison['evaluatedCycles'] == 20
            assert comparison['candidateFirstSuccessCycle'] == 12 and comparison['firstDivergenceCycle'] == 12
            assert comparison['finalCandidateResult']['terminated'] is False
        assert snapshot() == before
        bad = {**candidate, 'sourceDigests': {**candidate['sourceDigests'], 'helper.py': '0'*64}}
        try:
            audit_episode(root, 'project', 'episode', bad)
        except ValueError as error:
            assert 'digest mismatch' in str(error)
        else:
            raise AssertionError('invalid digest accepted')
        assert snapshot() == before
    print(json.dumps(report))
`;

async function pythonAudit(mode) {
  const { stdout } = await run('python3', ['-B', '-c', fixture, mode],
    { cwd: root, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } });
  return JSON.parse(stdout);
}

test('rubric audit finds the sole quiet blocker in the committed prefix without changing files', async () => {
  const result = await pythonAudit('original');
  assert.equal(result.readOnlyDiagnostic, true);
  assert.equal(result.originalReceiptUnchanged, true);
  assert.deepEqual(result.episode, {
    projectId: 'project', episodeId: 'episode', revision: 'revision', taskId: 'task', committedCycles: 20,
    scoreStatus: 'available', originalOutcome: { success: false, terminated: true, reward: 0, firstSuccessCycle: null },
  });
  assert.deepEqual(result.detailStats.quiet, { type: 'bool', trueCycles: 0, falseCycles: 20, longestTrueRun: 0, finalValue: false });
  assert.deepEqual(result.detailStats.placed, { type: 'bool', trueCycles: 20, falseCycles: 0, longestTrueRun: 20, finalValue: true });
  assert.deepEqual(result.detailStats.error, { type: 'number', min: 1, max: 20, finalValue: 1 });
  assert.deepEqual(result.detailStats.nested, { type: 'object' });
  assert.deepEqual(result.nearMisses, [{ startCycle: 0, endCycle: 19, cycleCount: 20, startTime: 0, endTime: .4,
    blockingKeys: ['quiet'], passingKeys: ['aligned', 'placed'], sampleDetails: { placed: true, aligned: true, quiet: false, error: 20 } }]);
  assert.deepEqual(result.topBlockers, [{ key: 'quiet', cycleCount: 20 }]);
  assert.equal('candidateComparison' in result, false);
});

test('candidate rubric replays the same reset and committed facts and stops at candidate termination', async () => {
  const { candidateComparison: result } = await pythonAudit('candidate');
  assert.equal(result.readOnlyDiagnostic, true);
  assert.equal(result.originalReceiptUnchanged, true);
  assert.equal(result.originalSuccess, false);
  assert.equal(result.candidateSuccess, true);
  assert.equal(result.originalFirstSuccessCycle, null);
  assert.equal(result.candidateFirstSuccessCycle, 12);
  assert.equal(result.firstDivergenceCycle, 12);
  assert.equal(result.evaluatedCycles, 13);
  assert.equal(result.firstDivergence.original.success, false);
  assert.equal(result.firstDivergence.candidate.success, true);
  assert.equal(result.finalCandidateResult.terminated, true);
  assert.equal(result.candidate.sourceRef, 'rubrics.py');
  assert.match(result.candidate.sourceDigest, /^[a-f0-9]{64}$/);
  assert.match(result.candidate.helperDigests['helper.py'], /^[a-f0-9]{64}$/);
});

test('rubric-audit validates CLI ids, path scope, duplicate files and remote ids before connecting', async () => {
  const call = (...args) => run(process.execPath, [cli, 'rubric-audit', ...args], { cwd: root });
  await assert.rejects(call('../project', 'episode'), /请选择项目及已发布回合/);
  await assert.rejects(call('project', '../episode'), /请选择项目及已发布回合/);
  await assert.rejects(call('project'), /请选择项目及已发布回合/);
  await assert.rejects(call('project', 'episode', 'candidate/rubrics.py', 'candidate/../helper.py'), /辅助源文件应位于入口目录/);
  await assert.rejects(call('project', 'episode', 'candidate/rubrics.py', 'candidate/rubrics.py'), /评分源文件名不能重复/);
  await assert.rejects(auditRubric('../project', 'episode'), /请选择项目及已发布回合/);
  await assert.rejects(auditRubric('project', '../../episode'), /请选择项目及已发布回合/);
});
