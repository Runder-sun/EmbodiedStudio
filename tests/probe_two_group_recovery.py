"""Crash the test process with 32 real score/record transactions active in each group."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from threading import Event, Lock
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe_two_group_service as bench
import probe_record_service as fixture
from probe_preparation_recovery import attach
from runtime import records


def path_for(root, i):
    return root / 'recovery/episodes' / f'lane-{i:02}'


def seed(root):
    sandbox = root / 'recovery'
    sandbox.mkdir(exist_ok=False)
    (sandbox / 'episodes').mkdir()
    bench.check_space(root)
    for k in range(4):
        source = root / 'source/episodes' / f'lane-{k}'
        with (source / 'transitions.jsonl').open('rb') as f:
            for _ in range(1012):
                line = f.readline()
            previous = json.loads(line)
            offset = f.tell()
            last = [previous, json.loads(f.readline()), json.loads(f.readline())]
            assert not f.read(1) and [s['cycleId'] for s in last] == [1011, 1012, 1013]
        idx = fixture.document(source / 'records.json')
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
        fixture.save(sandbox / f'seed-{k}.json', idx)
        fixture.save(sandbox / f'last-{k}.json', last)
        for i in range(k, 64, 4):
            p = path_for(root, i)
            p.mkdir()
            shutil.copytree(source / 'frames', p / 'frames')
            shutil.copyfile(source / 'transitions.jsonl', p / 'transitions.jsonl')


def reset(root):
    for i in range(64):
        p = path_for(root, i)
        idx = fixture.document(root / 'recovery' / f'seed-{i%4}.json')
        with (p / 'transitions.jsonl').open('r+b') as f:
            f.truncate(idx['committedBytes'])
            f.flush()
            os.fsync(f.fileno())
        records.atomic_json(p / 'records.json', idx)
        records._sync_directory(p)


def emit(message):
    os.write(1, (message + '\n').encode())


def crash(point):
    emit('HIT ' + point)
    os.kill(os.getpid(), signal.SIGKILL)


def write(root, point):
    with ExitStack() as stack:
        env, task, grade = bench.inputs(root)
        groups = [[], []]
        writers = [stack.enter_context(ThreadPoolExecutor(32)) for _ in groups]
        for i in range(64):
            lane = path_for(root, i)
            idx = fixture.document(lane / 'records.json')
            if point == 'retry' and idx['committedCycles'] == 1014:
                assert idx['terminated'] and idx['lastResult']['terminated']
                if idx['status'] != 'completed':
                    # A step can be durable before the interrupted writer closes the episode.
                    records.atomic_json(
                        lane / 'records.json', dict(idx, status='completed', endReason='completed')
                    )
                    records._sync_directory(lane)
                    emit('SEALED ' + lane.name)
                continue
            n = idx['committedCycles']
            assert n == (1013 if point == 'retry' else 1012)
            previous, penultimate, final = fixture.document(root / 'recovery' / f'last-{i%4}.json')
            if point == 'retry':
                with (lane / 'transitions.jsonl').open('r+b') as f:
                    f.seek(idx['committedBytes'])
                    tail = f.read()
                    if tail:
                        assert json.loads(tail) == final
                        f.truncate(idx['committedBytes'])
                        f.flush()
                        os.fsync(f.fileno())
                previous = penultimate
            rec = attach(stack, lane, idx, previous, env, task, grade)
            groups[i // 32].append((rec, penultimate, final))

        def submit(g, column):
            requests = [(v[0], fixture.transaction(v[column])) for v in groups[g]]
            if requests:
                records.commit_group(writers[g], requests)

        if point == 'retry':
            for g in range(2):
                submit(g, 2)
                for rec, _, last in groups[g]:
                    assert rec.cycles == 1014 and rec.last_result == last['rubricResult']
                    rec.close('completed')
                    emit('RETRIED ' + rec.directory.name)
            return
        for g in range(2):
            submit(g, 1)
        assert all(rec.cycles == 1013 for group in groups for rec, _, _ in group)
        emit('WARM 64 1013')
        gate = Event()
        lock = Lock()
        waiting = set()
        b_sessions = {rec.session for rec, _, _ in groups[1]}
        b_dirs = {rec.directory for rec, _, _ in groups[1]}
        a_dirs = {rec.directory for rec, _, _ in groups[0]}
        original_score = records._score_preview
        original_atomic = records.atomic_json
        replace = Path.replace

        def score(session, *args):
            result = original_score(session, *args)
            if point == 'ack-during-score' and session in b_sessions:
                gate.set()
                if not Event().wait(120):
                    raise TimeoutError('test process did not interrupt')
            return result

        def atomic(path, *args, **kw):
            callback = kw.get('staged_publish')
            if callback and path.parent in b_dirs and point == 'rename-during-stage':

                def staged(*fds):
                    with lock:
                        waiting.add(path.parent)
                        if len(waiting) == 32:
                            gate.set()
                    return callback(*fds)

                kw['staged_publish'] = staged
            return original_atomic(path, *args, **kw)

        def rename(temp, dest):
            if point == 'rename-during-stage' and dest.parent in a_dirs:
                if not gate.wait(120):
                    raise TimeoutError('B did not stage 32 indices')
                with lock:
                    replace(temp, dest)
                    crash(point)
            return replace(temp, dest)

        scheduler = bench.Scheduler()
        scheduler.install(stack)
        pool = stack.enter_context(ThreadPoolExecutor(2))

        def work(g, j, row):
            submit(g, 2)
            emit(f'ACK {g} 1014')
            if point == 'ack-during-score' and g == 0:
                if not gate.wait(120):
                    raise TimeoutError('B did not begin grading')
                crash(point)

        with patch.object(records, '_score_preview', score), patch.object(
            records, 'atomic_json', atomic
        ), patch.object(Path, 'replace', rename):
            scheduler.execute(pool, 'overlap', 1013, 1014, work, lambda row: None)
        raise AssertionError('crash boundary not reached')


def inspect(root, lane_index, complete):
    import hashlib

    old = bench.reader_snapshot()
    assert Path(records.__file__).resolve().is_relative_to(old)
    p = path_for(root, lane_index)
    src = root / 'source/episodes' / f'lane-{lane_index%4}'
    idx = fixture.document(p / 'records.json')
    batch = records.load_batch(p, idx['io'])
    n = batch['controlCycles']
    assert n in (1013, 1014) and batch['physicalSteps'] == n * 4 and batch['terminated'] == (n == 1014)
    tail = batch['uncommittedTail']
    assert tail == ((p / 'transitions.jsonl').stat().st_size > idx['committedBytes'])
    if complete:
        assert n == 1014 and not tail and batch['status'] == 'completed'
    frames = {}
    with (src / 'transitions.jsonl').open('rb') as source:
        for actual in batch['transitions']:
            assert actual == json.loads(source.readline())
            for f in actual['truthAfter']['cameraFrames'].values():
                frames[f['path']] = f['sha256']
    for f in batch['initialSnapshot']['truth']['cameraFrames'].values():
        frames[f['path']] = f['sha256']
    assert len(frames) == 204
    for path, digest in frames.items():
        assert hashlib.sha256((p / path).read_bytes()).hexdigest() == digest
    return dict(lane=lane_index, n=n, tail=tail, frames=len(frames))


def verify(root, complete):
    old_env = {**os.environ, 'PYTHONPATH': str(bench.reader_snapshot())}
    command = [
        sys.executable,
        '-BP',
        str(Path(__file__).resolve()),
        str(root),
        '--inspect',
        str(int(complete)),
    ]

    def part(offset):
        return json.loads(subprocess.check_output([*command, str(offset)], env=old_env))

    with ThreadPoolExecutor(4) as readers:
        result = sorted(
            (row for chunk in readers.map(part, range(4)) for row in chunk), key=lambda r: r['lane']
        )
    assert [r['lane'] for r in result] == list(range(64))
    return result


def run(root):
    seed(root)
    cmd = [sys.executable, '-BP', str(Path(__file__).resolve()), str(root), '--write']
    receipts = []
    for point in ('rename-during-stage', 'ack-during-score'):
        reset(root)
        child = subprocess.run([*cmd, point], text=True, capture_output=True)
        assert child.returncode == -signal.SIGKILL, (child.returncode, child.stderr)
        msgs = child.stdout.splitlines()
        assert 'WARM 64 1013' in msgs and 'HIT ' + point in msgs
        initial = verify(root, False)
        a, b = initial[:32], initial[32:]
        if point == 'rename-during-stage':
            assert sum(row['n'] == 1014 for row in a) == 1 and all(
                row['n'] == 1013 and row['tail'] for row in b
            )
            assert not any(x.startswith('ACK ') for x in msgs)
        else:
            assert 'ACK 0 1014' in msgs and 'ACK 1 1014' not in msgs
            assert all(row['n'] == 1014 and not row['tail'] for row in a)
            assert all(row['n'] == 1013 and not row['tail'] for row in b)
        retry = subprocess.check_output([*cmd, 'retry'], text=True).splitlines()
        expected = [
            ('RETRIED' if row['n'] == 1013 else 'SEALED') + f" lane-{row['lane']:02}" for row in initial
        ]
        assert sorted(retry) == sorted(expected)
        final = verify(root, True)

        def identities():
            return [
                (s.st_size, s.st_ino, s.st_mtime_ns)
                for i in range(64)
                for f in ('transitions.jsonl', 'records.json')
                for s in [(path_for(root, i) / f).stat()]
            ]

        old = identities()
        assert not subprocess.check_output([*cmd, 'retry']) and old == identities()
        receipt = dict(
            point=point,
            returncode=child.returncode,
            messages=msgs,
            initial=initial,
            final=final,
            retried=sum(msg.startswith('RETRIED ') for msg in retry),
            sealedWithoutReplay=sum(msg.startswith('SEALED ') for msg in retry),
            secondRetryNoWrites=True,
        )
        receipts.append(receipt)
        print(json.dumps(dict(point=point, retried=receipt['retried'], verified=len(final))), flush=True)
    fixture.save(root / 'recovery/result.json', receipts)


if __name__ == '__main__':
    r = Path(sys.argv[1]).resolve()
    assert r.parent.name == 'verification' and r.name.startswith('pipeline-two-')
    if len(sys.argv) == 2:
        run(r)
    elif sys.argv[2] == '--inspect':
        print(json.dumps([inspect(r, i, bool(int(sys.argv[3]))) for i in range(int(sys.argv[4]), 64, 4)]))
    elif sys.argv[2] == '--write':
        write(r, sys.argv[3])
    else:
        raise ValueError('unexpected qualification option')
