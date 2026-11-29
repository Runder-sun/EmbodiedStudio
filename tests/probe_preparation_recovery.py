"""Kill the isolated real recorder during its final scored row, then verify its durable prefix."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe_two_group_service import inputs, reader_snapshot
from runtime import records

POINTS = ('scored', 'staged', 'rawSynced', 'indexSynced', 'renamed', 'directorySynced', 'acknowledged')


def read(p):
    return json.loads(p.read_bytes())


def source(root, i):
    return root / 'source/episodes' / f'lane-{i}'


def lanes(root):
    return sorted((root / 'single-recovery').glob('lane-*'))


def seed(root):
    (root / 'single-recovery').mkdir(exist_ok=False)
    assert shutil.disk_usage(root).free > 33 * 1024 ** 3
    for i in range(2):
        src = source(root, i)
        lane = root / 'single-recovery' / f'lane-{i}'
        lane.mkdir()
        shutil.copytree(src / 'frames', lane / 'frames')
        with (src / 'transitions.jsonl').open('rb') as f, (lane / 'transitions.jsonl').open('xb') as dst:
            for _ in range(1012):
                line = f.readline()
                dst.write(line)
            previous = json.loads(line)
            rows = [json.loads(f.readline()), json.loads(f.readline())]
            assert not f.read(1) and previous['cycleId'] == 1011
            dst.flush()
            os.fsync(dst.fileno())
            offset = dst.tell()
        idx = read(src / 'records.json')
        idx.pop('endReason')
        idx.update(
            status='running',
            committedBytes=offset,
            committedCycles=1012,
            physicalSteps=4048,
            lastResult=previous['rubricResult'],
            terminated=previous['terminated'],
            truncated=previous['truncated'],
        )
        records.atomic_json(lane / 'seed.json', idx)
        records.atomic_json(lane / 'last-three.json', [previous, *rows])


def reset(lane):
    idx = read(lane / 'seed.json')
    with (lane / 'transitions.jsonl').open('r+b') as f:
        f.truncate(idx['committedBytes'])
        f.flush()
        os.fsync(f.fileno())
    records.atomic_json(lane / 'records.json', idx)
    records._sync_directory(lane)


def attach(stack, lane, idx, previous, environment, task, grade):
    # Restore this known joint-only fixture from its durable row and explicit rubric state.
    # Bootstrap in an EMPTY directory: Recorder.__init__ opens its raw path for writing.
    from runtime.worker import RubricSession
    from tempfile import TemporaryDirectory

    scratch = stack.enter_context(TemporaryDirectory(dir=lane))
    session = RubricSession(task, grade, max_seconds=900, record_root=lane)
    stack.callback(session.close)
    rec = records.Recorder(
        scratch,
        io=environment['io'],
        recording=task.recording,
        task=environment['tasks'][0],
        pack_small_arrays=True,
    )
    rec.begin(idx['initialSnapshot'], session)
    rec.file.close()
    rec.directory = lane
    rec.file = (lane / 'transitions.jsonl').open('a')
    stack.callback(rec.close, 'interrupted')
    rec.cycles, rec.physical_steps, rec.index = idx['committedCycles'], idx['physicalSteps'], idx
    rec._committed_observation = deepcopy(previous['nextObservation'])
    rec._committed_truth = deepcopy(previous['truthAfter'])
    session.state, session.last_result = deepcopy(previous['rubricState']), deepcopy(previous['rubricResult'])
    assert not any(records.array_references(previous))
    return rec


def die(point, name, lane):
    if point == name:
        os.write(1, f'HIT {point} {lane}\n'.encode())
        os.kill(os.getpid(), signal.SIGKILL)


def publish(root, point):
    from probe_record_service import transaction

    with ExitStack() as stack:
        pool = stack.enter_context(ThreadPoolExecutor(2))
        env, task, grade = inputs(root)
        active = []
        for lane in lanes(root):
            idx = read(lane / 'records.json')
            if point == 'retry' and idx['committedCycles'] == 1014:
                assert idx['terminated'] and idx['lastResult']['terminated']
                if idx['status'] != 'completed':
                    records.atomic_json(lane/'records.json', dict(idx, status='completed', endReason='completed'))
                    records._sync_directory(lane)
                    os.write(1, f'SEALED {lane.name}\n'.encode())
                continue
            n = idx['committedCycles']
            assert n == (1013 if point == 'retry' else 1012)
            previous, penultimate, last = read(lane / 'last-three.json')
            if point == 'retry':
                with (lane / 'transitions.jsonl').open('r+b') as f:
                    f.seek(idx['committedBytes'])
                    tail = f.read()
                    if tail:
                        assert json.loads(tail) == last
                        f.truncate(idx['committedBytes'])
                        f.flush()
                        os.fsync(f.fileno())
                previous = penultimate
            rec = attach(stack, lane, idx, previous, env, task, grade)
            active.append((rec, penultimate, last))
        if not active:
            return
        if point != 'retry':
            records.commit_group(pool, [(r, transaction(row)) for r, row, _ in active])
            assert all(r.cycles == 1013 for r, _, _ in active)
            os.write(1, b'WARM 1013\n')
        original_score = records._score_preview

        def score(session, *args):
            result = original_score(session, *args)
            if session is active[0][0].session:
                die(point, 'scored', active[0][0].directory.name)
            return result

        atomic = records.atomic_json
        first_index_fd = None

        def stage(path, *args, **kw):
            cb = kw.get('staged_publish')
            if cb and path.parent == active[0][0].directory:

                def before_submit(*fds):
                    nonlocal first_index_fd
                    first_index_fd = fds[0]
                    die(point, 'staged', path.parent.name)
                    return cb(*fds)

                kw['staged_publish'] = before_submit
            return atomic(path, *args, **kw)

        replace = Path.replace

        def rename(src, dst):
            result = replace(src, dst)
            die(point, 'renamed', dst.parent.name)
            return result

        syncdir = records._sync_directory

        def directory(p):
            syncdir(p)
            die(point, 'directorySynced', p.name)

        fsync = os.fsync

        def sync(fd):
            if point == 'renamed' and fd == active[1][0].file.fileno():
                if not Event().wait(20):
                    raise TimeoutError('peer index was not published')
            fsync(fd)
            if fd == active[0][0].file.fileno():
                die(point, 'rawSynced', active[0][0].directory.name)
            if fd == first_index_fd:
                die(point, 'indexSynced', active[0][0].directory.name)

        with ExitStack() as hooks:
            for owner, name, op in [
                (records, '_score_preview', score),
                (records, 'atomic_json', stage),
                (Path, 'replace', rename),
                (records, '_sync_directory', directory),
                (os, 'fsync', sync),
            ]:
                hooks.enter_context(patch.object(owner, name, op))
            records.commit_group(pool, [(r, transaction(row)) for r, _, row in active])
            for r, _, row in active:
                assert r.cycles == 1014 and r.last_result == row['rubricResult']
                os.write(1, f'ACK {r.directory.name}\n'.encode())
            die(point, 'acknowledged', 'all')
        # Successful known-row retries close using the real terminal state.
        for r, _, _ in active:
            r.close('completed')


def inspect(root):
    result = {}
    for i, lane in enumerate(lanes(root)):
        idx = read(lane / 'records.json')
        batch = records.load_batch(lane, idx['io'])
        n = batch['controlCycles']
        assert n in (1013, 1014) and batch['physicalSteps'] == 4 * n and batch['terminated'] == (n == 1014)
        with (source(root, i) / 'transitions.jsonl').open('rb') as raw:
            for row in batch['transitions']:
                assert row == json.loads(raw.readline())
        assert batch['uncommittedTail'] == (
            (lane / 'transitions.jsonl').stat().st_size > idx['committedBytes']
        )
        result[lane.name] = dict(cycles=n, tail=batch['uncommittedTail'], status=batch['status'])
    print(json.dumps(result))


def run(root):
    seed(root)
    cmd = [sys.executable, '-BP', str(Path(__file__).resolve()), str(root)]
    old = reader_snapshot()
    old_env = {**os.environ, 'PYTHONPATH': str(old)}

    def verify():
        return json.loads(subprocess.check_output(cmd + ['--inspect'], env=old_env))

    for point in POINTS:
        for lane in lanes(root):
            reset(lane)
        child = subprocess.run(cmd + ['--publish', point], capture_output=True, text=True)
        assert child.returncode == -signal.SIGKILL, (child.stdout, child.stderr)
        msgs = child.stdout.splitlines()
        assert 'WARM 1013' in msgs and any(m.startswith('HIT ' + point + ' ') for m in msgs)
        initial = verify()
        if point in ('scored', 'staged', 'rawSynced', 'indexSynced'):
            assert initial['lane-0']['cycles'] == 1013 and initial['lane-0']['tail'] == (point != 'scored')
        if point == 'renamed':
            assert sorted(v['cycles'] for v in initial.values()) == [1013, 1014]
        if point in ('directorySynced', 'acknowledged'):
            assert max(v['cycles'] for v in initial.values()) == 1014
        for line in msgs:
            if line.startswith('ACK '):
                assert initial[line.split()[1]]['cycles'] == 1014
        retry = subprocess.check_output(cmd + ['--publish', 'retry'], text=True).splitlines()
        expected = [('ACK ' if v['cycles'] == 1013 else 'SEALED ') + k for k, v in initial.items()
                    if v['cycles'] == 1013 or v['status'] != 'completed']
        assert sorted(retry) == sorted(expected)
        final = verify()
        assert all(v == dict(cycles=1014, tail=False, status='completed') for v in final.values())

        def identity():
            return [
                (s.st_size, s.st_mtime_ns, s.st_ino)
                for p in lanes(root)
                for name in ('records.json', 'transitions.jsonl')
                for s in [(p / name).stat()]
            ]

        before = identity()
        assert not subprocess.check_output(cmd + ['--publish', 'retry']) and before == identity()
        print(
            json.dumps(
                dict(
                    point=point,
                    signals=msgs,
                    initial=initial,
                    retry=retry,
                    final=final,
                    secondRetryNoWrite=True,
                )
            ),
            flush=True,
        )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--publish', choices=(*POINTS, 'retry'))
    parser.add_argument('--inspect', action='store_true')
    args = parser.parse_args()
    assert args.root.parent.name == 'verification' and args.root.name.startswith('pipeline-two-')
    if args.publish:
        publish(args.root, args.publish)
    elif args.inspect:
        assert Path(records.__file__).resolve().is_relative_to(reader_snapshot())
        inspect(args.root)
    else:
        run(args.root)
