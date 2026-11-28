"""Isolated two-group qualification of the existing per-step durable recorder."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import gc
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event, Lock, local
from time import monotonic
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import probe_record_service as fixture

WIDTH = 32
STEPS = 1014
BLOCK = 50
GIB = 1024 ** 3


def reader_snapshot():
    path = Path(os.environ['EMBODIEDSTUDIO_READER_SNAPSHOT']).resolve(strict=True)
    if not (path / 'runtime/records.py').is_file():
        raise ValueError('expected a frozen reader snapshot containing runtime/records.py')
    return path


def check_space(root):
    free = shutil.disk_usage(root).free
    if free < 40 * GIB:
        raise OSError(f'only {free} bytes available on the verification disk')


def inputs(root):
    from runtime.scene import Task

    bundle = fixture.document(root / 'source/input-contract.json')
    index = fixture.document(root / 'source/episodes/lane-0/records.json')
    spec, grade = bundle['task'], bundle['grade']
    code = grade['sourceFiles'][grade['sourceRef']]
    assert bundle['io'] == index['io'] and spec['recording'] == index['recording']
    assert spec['parameters']['seconds'] == 20.28 and spec['execution']['physicalSeconds'] == 21
    assert set(grade['sourceFiles']) == {grade['sourceRef']} and not grade['helperDigests']
    assert hashlib.sha256(code.encode()).hexdigest() == grade['sourceDigest'] == index['rubric']['sourceDigest']
    return {'io': bundle['io'], 'tasks': [spec]}, Task(**spec), grade


class Scheduler:
    """One preparation slot, one publication slot, one outstanding step per group."""

    def __init__(self):
        self.thread = local()
        self.disk = Lock()

    def install(self, stack):
        from runtime import policy_batch

        original = policy_batch.run_policy_batch

        def batched(count, write, flush):
            event, stats = self.thread.current

            def publish(staged):
                stats['staged'] = monotonic()
                with self.disk:
                    stats['pubStart'] = monotonic()
                    event.set()
                    try:
                        return flush(staged)
                    finally:
                        stats['pubEnd'] = monotonic()

            return original(count, write, publish)

        stack.enter_context(patch.object(policy_batch, 'run_policy_batch', batched))

    def execute(self, pool, mode, start, stop, work, accepted):
        pending = [None, None]
        trace = []

        def join(group):
            if pending[group] is not None:
                result = pending[group].result()
                pending[group] = None
                accepted(result)

        def perform(group, step, event):
            row = dict(group=group, step=step, start=monotonic())
            self.thread.current = event, row
            try:
                work(group, step, row)
                row['end'] = monotonic()
                return row
            finally:
                # Wake the coordinator even if preparation failed before reaching flush.
                event.set()
                del self.thread.current

        for step in range(start, stop):
            for group in range(2):
                join(group)
                event = Event()
                future = pending[group] = pool.submit(perform, group, step, event)
                trace.append(future)
                if mode == 'serial':
                    join(group)
                else:
                    event.wait()
                    if future.done():
                        join(group)
        for group in range(2):
            join(group)
        return [f.result() for f in trace]


def open_group(stack, directory, group, sources, env, task, grade):
    import imageio.v2 as imageio
    from runtime import worker, records

    lanes = []
    for j in range(WIDTH):
        i = group * WIDTH + j
        src = sources[i % len(sources)]
        path = directory / f'lane-{i:02}'
        path.mkdir()
        (path / 'videos').mkdir()
        session = worker.RubricSession(task, grade, max_seconds=900, record_root=path)
        stack.callback(session.close)
        rec = records.Recorder(
            path, io=env['io'], recording=task.recording, task=env['tasks'][0], pack_small_arrays=True
        )
        stack.callback(
            lambda r=rec: r.close('completed' if r.episode_done and r.cycles == STEPS else 'interrupted')
        )
        videos = {}
        for spec in task.recording['cameras']:
            name = spec['cameraId']
            movie = path / 'videos' / (name + '.mp4')
            writer = videos[name] = imageio.get_writer(
                str(movie),
                fps=spec['rateHz'],
                codec='libx264',
                quality=7,
                macro_block_size=1,
                output_params=['-threads', '1'],
            )
            stack.callback(fixture.finish_video, writer, movie)
        for item in src.pixels[0]:
            fixture.write_frame(path, videos, item)
        rec.begin(src.index['initialSnapshot'], session)
        lanes.append((rec, src, videos))
    return lanes


def read_concurrent(output):
    from runtime import records

    manifest = fixture.document(output / 'inputs.json')
    assert Path(records.__file__).resolve().is_relative_to(Path(manifest['readerSnapshot']))
    for line in sys.stdin:
        job = json.loads(line)
        start = monotonic()
        path, src = Path(job['path']), Path(job['source'])
        if job['kind'] == 'sealed':
            n = fixture.read_lane(path, src, False)['cycles']
            tail = False
        else:
            data = records.load_batch(path, fixture.document(src / 'records.json')['io'])
            n, tail = data['controlCycles'], data['uncommittedTail']
            assert job['atLeast'] <= n <= STEPS and data['physicalSteps'] == 4 * n
            assert data['terminated'] == (n == STEPS)
            with (src / 'transitions.jsonl').open('rb') as raw:
                for row in data['transitions']:
                    assert row == json.loads(raw.readline())
            del data
        print(json.dumps(dict(**job, n=n, tail=tail, start=start, end=monotonic())), flush=True)
        gc.collect()


def intersection(rows):
    by_group = [[r for r in rows if r['group'] == g] for g in range(2)]
    total = 0.0
    for g in range(2):
        pubs = by_group[1 - g]
        j = 0
        for a in by_group[g]:
            while j < len(pubs) and pubs[j]['pubEnd'] <= a['start']:
                j += 1
            k = j
            while k < len(pubs) and pubs[k]['pubStart'] < a['staged']:
                total += max(0.0, min(a['staged'], pubs[k]['pubEnd']) - max(a['start'], pubs[k]['pubStart']))
                k += 1
    return total


def run(root, name):
    from runtime import records

    assert root.parent.name == 'verification' and root.name.startswith('pipeline-two-')
    assert Path(records.__file__).resolve() == root / 'snapshot/runtime/records.py'
    check_space(root)
    output = root / name
    output.mkdir(exist_ok=False)
    directory = output / 'episodes'
    directory.mkdir()
    start = monotonic()
    paths = [root / 'source/episodes' / f'lane-{i}' for i in range(4)]
    assert fixture.document(root / 'source/qualification.json')['exitCode'] == 0
    expected_dev = root.stat().st_dev
    assert all(p.stat().st_dev == expected_dev for p in [*paths, directory])
    old = reader_snapshot()
    fixture.save(
        output / 'inputs.json',
        dict(
            sources=list(map(str, paths)),
            lanes=64,
            groups=2,
            perGroup=32,
            readerSnapshot=str(old),
            name=name,
            device=[os.major(expected_dev), os.minor(expected_dev)],
            cycles=STEPS,
            uniquePhysicalEpisodes=4,
            newPhysicsSteps=0,
            recordDigest=hashlib.sha256(Path(records.__file__).read_bytes()).hexdigest(),
        ),
    )
    sources = [fixture.source_data(p) for p in paths]
    env, task, grade = inputs(root)
    counters = [0, 0]
    sent = 0
    live_sent = set()
    blocks = []
    reader_env = {**os.environ, 'PYTHONPATH': str(old)}
    with (output / 'concurrent.jsonl').open('x') as log, subprocess.Popen(
        [sys.executable, '-BP', str(Path(__file__).resolve()), '--read-live', str(output)],
        stdin=subprocess.PIPE,
        stdout=log,
        env=reader_env,
        text=True,
    ) as bg:

        def send(job):
            bg.stdin.write(json.dumps(job) + '\n')
            bg.stdin.flush()

        last_live_block = 0

        def accepted(row):
            nonlocal last_live_block
            nonlocal sent
            g, j = row['group'], row['step']
            assert j == counters[g]
            counters[g] += 1
            if name == 'sustained' and min(counters) // BLOCK > last_live_block:
                last_live_block = min(counters) // BLOCK
                print(json.dumps(dict(trial=name, committedPerLane=min(counters))), flush=True)
                check_space(root)
            while sent < sum(counters) * WIDTH // STEPS:
                src = paths[sent % 4]
                send(dict(kind='sealed', path=str(src), source=str(src)))
                sent += 1
            if counters[g] in (100, 500, 900):
                key = (g, counters[g])
                assert key not in live_sent
                live_sent.add(key)
                i = g * WIDTH + (counters[g] // 100) % WIDTH
                send(
                    dict(
                        kind='live',
                        path=str(directory / f'lane-{i:02}'),
                        source=str(paths[i % 4]),
                        atLeast=counters[g],
                    )
                )

        try:
            with ExitStack() as stack:
                scheduler = Scheduler()
                scheduler.install(stack)
                media = stack.enter_context(ThreadPoolExecutor(WIDTH))
                groups = [open_group(stack, directory, g, sources, env, task, grade) for g in range(2)]
                writers = [stack.enter_context(ThreadPoolExecutor(WIDTH)) for _ in groups]
                pool = stack.enter_context(ThreadPoolExecutor(2))

                def work(g, j, row):
                    lanes = groups[g]
                    fs = [
                        media.submit(fixture.write_frame, r.directory, video, item)
                        for r, s, video in lanes
                        for item in s.pixels.get(4 * (j + 1), [])
                    ]
                    for f in fs:
                        f.result()
                    row['mediaEnd'] = monotonic()
                    records.commit_group(
                        writers[g], [(r, fixture.transaction(s.rows[j])) for r, s, _ in lanes]
                    )
                    assert all(r.cycles == j + 1 for r, _, _ in lanes)

                trace = []
                began = monotonic()
                # In the two counterbalanced runs each switch starts with a drained queue.
                # The sustained run has no drain between reporting windows.
                if name == 'sustained':
                    trace = scheduler.execute(pool, 'overlap', 0, STEPS, work, accepted)
                for k, lo in enumerate(range(0, STEPS, BLOCK)):
                    hi = min(STEPS, lo + BLOCK)
                    mode = ('serial', 'overlap', 'overlap', 'serial')[k % 4]
                    if name == 'reverse':
                        mode = 'overlap' if mode == 'serial' else 'serial'
                    if name == 'sustained':
                        mode = 'overlap'
                    t = monotonic()
                    if name == 'sustained':
                        rows = trace[lo * 2 : hi * 2]
                        t = blocks[-1]['end'] if blocks else began
                        end = max(row['end'] for row in rows)
                    else:
                        rows = scheduler.execute(pool, mode, lo, hi, work, accepted)
                        end = monotonic()
                        trace.extend(rows)
                    overlap = intersection(rows)
                    assert mode == 'overlap' or overlap == 0
                    block = dict(
                        block=k,
                        mode=mode,
                        lo=lo,
                        hi=hi,
                        start=t,
                        end=end,
                        steps=64 * (hi - lo),
                        seconds=end - t,
                        sps=64 * (hi - lo) / (end - t),
                        overlap=overlap,
                    )
                    blocks.append(block)
                    print(json.dumps(dict(trial=name, **block)), flush=True)
                    check_space(root)
                active_end = monotonic()
                assert counters == [STEPS, STEPS] and sent == 64 and len(live_sent) == 6
                assert all(
                    r.episode_done and r.last_result == s.index['lastResult']
                    for grp in groups
                    for r, s, _ in grp
                )
            sealed = monotonic()
        finally:
            bg.stdin.close()
        if bg.wait():
            raise RuntimeError('concurrent training reader failed')
    with (output / 'final-reader.jsonl').open('x') as log:
        subprocess.run(
            [sys.executable, '-BP', str(Path(fixture.__file__).resolve()), '--read', str(output)],
            stdout=log,
            env=reader_env,
            check=True,
        )
    finish = monotonic()
    receipts = [json.loads(s) for s in (output / 'final-reader.jsonl').read_text().splitlines()]
    concurrent = [json.loads(s) for s in (output / 'concurrent.jsonl').read_text().splitlines()]
    assert len(receipts) == 65 and len(concurrent) == 70
    assert all(r['cycles'] == STEPS and r['frames'] == 204 and len(r['videos']) == 2 for r in receipts[:-1])
    fixture.save(output / 'trace.json', trace)
    fixture.save(
        output / 'result.json',
        dict(
            trial=name,
            blocks=blocks,
            steps=64 * STEPS,
            activeSeconds=active_end - began,
            activeSps=64 * STEPS / (active_end - began),
            setupSeconds=began - start,
            sealSeconds=sealed - active_end,
            throughOldReadSeconds=finish - start,
            throughOldReadSps=64 * STEPS / (finish - start),
            activeStart=began,
            activeEnd=active_end,
            concurrentFinishedDuringActive=sum(began <= r['end'] <= active_end for r in concurrent),
            finalReaderSeconds=receipts[-1]['readerSeconds'],
            rawBytes=sum(r['rawBytes'] for r in receipts[:-1]),
            allocatedBytes=fixture.allocated(output),
            images=64 * 204,
            videos=128,
        ),
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--trial', choices=('forward', 'reverse', 'sustained'))
    parser.add_argument('--read-live', type=Path)
    args = parser.parse_args()
    if args.read_live:
        read_concurrent(args.read_live)
    elif args.root and args.trial:
        run(args.root.resolve(), args.trial)
    else:
        parser.error('specify a verification root and trial')
