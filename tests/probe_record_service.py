"""System verification only. Replay frozen physical measurements through the real recording service.

No physics, rendering, policy execution, or dataset publication takes place here.
Run under the recording snapshot; --read uses a separate frozen training interpreter.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
import argparse
import gc
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time


sys.path.insert(0, str(Path(__file__).resolve().parent))

CYCLES = 1014


# Limits only for this isolated shared-disk qualification.
GIB = 1024 ** 3
SPACE_FLOOR = 32 * GIB
OUTPUT_BUDGET = 4 * GIB


def check_space(path, projected=0):
    available = shutil.disk_usage(path).free
    if projected > OUTPUT_BUDGET or available < SPACE_FLOOR + projected:
        raise OSError(f'qualification capacity: {available} free bytes, {projected} requested')
    return available


def allocated(path):
    total = 0
    for item in path.rglob('*'):
        try:
            total += item.stat().st_blocks * 512
        except FileNotFoundError:
            pass  # A peer may have published its temporary index.
    return total


def document(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


@dataclass
class Source:
    directory: Path
    index: dict
    rows: list
    pixels: dict


def source_data(directory):
    import numpy as np
    from PIL import Image

    index = document(directory / 'records.json')
    with (directory / 'transitions.jsonl').open('rb') as stream:
        rows = [json.loads(line) for line in stream]
        assert stream.tell() == index['committedBytes']
    assert len(rows) == index['committedCycles'] == CYCLES and index['physicalSteps'] == 4 * CYCLES
    frames = {}
    for state in [index['initialSnapshot']['truth'], *(row['truthAfter'] for row in rows)]:
        for frame in state['cameraFrames'].values():
            frames[frame['path']] = frame
    pixels = {}
    for path, frame in frames.items():
        body = (directory / path).read_bytes()
        assert hashlib.sha256(body).hexdigest() == frame['sha256']
        with Image.open(io.BytesIO(body)) as image:
            rgb = np.asarray(image.convert('RGB')).copy()
        rgb.flags.writeable = False
        pixels.setdefault(frame['physicsStep'], []).append((frame, rgb))
    assert len(frames) == 204
    return Source(directory, index, rows, pixels)


def write_frame(directory, videos, item):
    from PIL import Image

    frame, pixels = item
    path = directory / frame['path']
    path.parent.mkdir(exist_ok=True, parents=True)
    with io.BytesIO() as encoded:
        Image.fromarray(pixels).save(encoded, format='PNG', compress_level=6)
        with encoded.getbuffer() as body, path.open('xb') as output:
            output.write(body)
            output.flush()
            os.fsync(output.fileno())
            assert hashlib.sha256(body).hexdigest() == frame['sha256']
    videos[frame['cameraId']].append_data(pixels)


def finish_video(writer, path):
    writer.close()
    with path.open('rb') as stream:
        os.fsync(stream.fileno())


def transaction(row):
    return dict(
        before=row['observation'],
        after=row['nextObservation'],
        events=row['events'],
        target_action=row['targetAction'],
        executed_action=row['executedAction'],
        truth_before=row['truthBefore'],
        truth_after=row['truthAfter'],
        physical_steps=row['physicalSteps'],
        physical_samples=row['physicalSamples'],
        truncated=row['truncated'],
    )


def read_lane(directory, source, verify_media):
    from runtime.records import load_batch

    index = document(source / 'records.json')
    batch = load_batch(directory, index['io'])
    assert batch['controlCycles'] == CYCLES and batch['physicalSteps'] == CYCLES * 4
    assert batch['terminated'] and not batch['uncommittedTail'] and batch['lastResult'] == index['lastResult']
    with (source / 'transitions.jsonl').open('rb') as raw:
        for actual, original in zip(batch['transitions'], raw, strict=True):
            assert actual == json.loads(original)
    frames = {}
    for state in [batch['initialSnapshot']['truth'], *(r['truthAfter'] for r in batch['transitions'])]:
        for frame in state['cameraFrames'].values():
            frames[frame['path']] = frame['sha256']
    assert len(frames) == 204
    videos = {}
    if verify_media:
        for name, digest in frames.items():
            assert hashlib.sha256((directory / name).read_bytes()).hexdigest() == digest
        for video in sorted((directory / 'videos').glob('*.mp4')):
            stream = json.loads(
                subprocess.check_output(
                    [
                        'ffprobe',
                        '-v',
                        'error',
                        '-threads',
                        '1',
                        '-count_frames',
                        '-select_streams',
                        'v:0',
                        '-show_entries',
                        'stream=codec_name,nb_read_frames,width,height,r_frame_rate',
                        '-of',
                        'json',
                        str(video),
                    ]
                )
            )['streams'][0]
            assert (
                stream['codec_name'],
                int(stream['nb_read_frames']),
                stream['width'],
                stream['height'],
                stream['r_frame_rate'],
            ) == ('h264', 102, 160, 120, '5/1')
            videos[video.stem] = stream
        assert set(videos) == {c['cameraId'] for c in index['recording']['cameras']}
    return dict(
        directory=str(directory),
        cycles=CYCLES,
        frames=len(frames),
        videos=videos,
        rawBytes=(directory / 'transitions.jsonl').stat().st_size,
    )


def reader(output, background):
    import runtime.records as records

    manifest = document(output / 'inputs.json')
    assert Path(records.__file__).resolve().is_relative_to(Path(manifest['readerSnapshot']).resolve())
    sources = [Path(p) for p in manifest['sources']]
    jobs = (
        ((Path(s.strip()), Path(s.strip())) for s in sys.stdin if s.strip())
        if background
        else (
            (output / 'episodes' / f'lane-{i:02}', sources[i % len(sources)])
            for i in range(manifest['lanes'])
        )
    )
    t = time.monotonic()
    for directory, source in jobs:
        result = read_lane(directory, source, not background)
        print(json.dumps(result), flush=True)
        gc.collect()
    print(json.dumps(dict(readerSeconds=time.monotonic() - t)), flush=True)


def record_lanes(root, output, indices, ready, progress, barrier=None):
    import imageio.v2 as imageio
    from runtime import records, worker, policy_batch
    from unittest.mock import patch

    from probe_two_group_service import inputs
    environment, task, grade = inputs(root)
    sources = [source_data(root/'source/episodes'/f'lane-{i}') for i in range(4)]
    photos = commits = 0.0
    latencies = []
    sync_seconds = wait_seconds = 0.0
    original_batch = policy_batch.run_policy_batch

    def coordinated(count, write, flush):
        def release(staged):
            nonlocal sync_seconds, wait_seconds
            t = time.monotonic()
            if barrier is not None:
                barrier.wait()
            decision = time.monotonic()
            try:
                return flush(staged)
            finally:
                sync_seconds += time.monotonic() - decision
                wait_seconds += decision - t

        return original_batch(count, write, release)

    with ExitStack() as stack:
        stack.enter_context(patch.object(policy_batch, 'run_policy_batch', coordinated))
        media = stack.enter_context(ThreadPoolExecutor(len(indices)))
        writers = stack.enter_context(ThreadPoolExecutor(len(indices)))
        lanes = []
        for i in indices:
            src = sources[i % 4]
            directory = output / 'episodes' / f'lane-{i:02}'
            directory.mkdir()
            (directory / 'videos').mkdir()
            session = worker.RubricSession(task, grade, max_seconds=900, record_root=directory)
            stack.callback(session.close)
            rec = records.Recorder(
                directory,
                io=environment['io'],
                recording=task.recording,
                task=environment['tasks'][0],
                pack_small_arrays=True,
            )
            # Mark incomplete prefixes truthfully if any participating writer fails.
            stack.callback(
                lambda r=rec: r.close('completed' if r.episode_done and r.cycles == CYCLES else 'interrupted')
            )
            videos = {}
            for spec in task.recording['cameras']:
                name = spec['cameraId']
                path = directory / 'videos' / (name + '.mp4')
                videos[name] = imageio.get_writer(
                    str(path),
                    fps=spec['rateHz'],
                    codec='libx264',
                    quality=7,
                    macro_block_size=1,
                    output_params=['-threads', '1'],
                )
                stack.callback(finish_video, videos[name], path)
            for item in src.pixels[0]:
                write_frame(directory, videos, item)
            rec.begin(src.index['initialSnapshot'], session)
            lanes.append((rec, videos, src))
        ready()
        began = time.monotonic()
        cpu_start = time.process_time()
        for j in range(CYCLES):
            check_space(output, 128 * 1024 ** 2)
            if indices[0] == 0 and j % 32 == 0 and allocated(output) > OUTPUT_BUDGET - 128 * 1024 ** 2:
                raise OSError('isolated output reached its space budget')
            t = time.monotonic()
            futures = [
                media.submit(write_frame, r.directory, videos, item)
                for r, videos, src in lanes
                for item in src.pixels.get(4 * (j + 1), [])
            ]
            for future in futures:
                future.result()
            split = time.monotonic()
            records.commit_group(writers, [(r, transaction(src.rows[j])) for r, _, src in lanes])
            end = time.monotonic()
            photos += split - t
            commits += end - split
            latencies.append(end - t)
            progress(j + 1, end)
        commit_end = time.monotonic()
        cpu_seconds = time.process_time() - cpu_start
        assert all(r.last_result == src.index['lastResult'] and r.episode_done for r, _, src in lanes)
    return dict(
        began=began,
        end=commit_end,
        sealed=time.monotonic(),
        mediaSeconds=photos,
        commitSeconds=commits,
        syncSeconds=sync_seconds,
        crossShardWaitSeconds=wait_seconds,
        cpuSeconds=cpu_seconds,
        p50CycleMs=1000 * sorted(latencies)[len(latencies) // 2],
        p95CycleMs=1000 * sorted(latencies)[int(len(latencies) * 0.95)],
    )


def shard(index, root, output, indices, events, gate, barrier):
    import traceback

    def ready():
        events.put(('ready', index, None))
        gate.wait()

    def progress(cycle, stamp):
        events.put(('progress', index, (cycle, stamp)))

    try:
        stats = record_lanes(root, output, indices, ready, progress, barrier)
        events.put(('done', index, stats))
    except BaseException:
        barrier.abort()
        gate.set()
        events.put(('error', index, traceback.format_exc()))
        raise


def run(args):
    import multiprocessing
    from queue import Empty

    root = args.root.resolve()
    output = args.output.resolve()
    if root.parent.name != 'verification' or not root.name.startswith('pipeline-two-') or output.parent != root:
        raise ValueError('requires an isolated verification directory')
    count = args.lanes
    if count % args.shards:
        raise ValueError('shards must evenly divide the requested lanes')
    free_before = check_space(output.parent, OUTPUT_BUDGET)
    output.mkdir(exist_ok=False)
    (output / 'episodes').mkdir()
    start = time.monotonic()
    sources = [root/'source/episodes'/f'lane-{i}' for i in range(4)]
    projected = sum(
        (sources[i % 4] / 'transitions.jsonl').stat().st_size
        + sum(f.stat().st_size for f in (sources[i % 4] / 'frames').rglob('*.png'))
        + 24 * 1024 ** 2
        for i in range(count)
    )
    check_space(output, projected)
    from probe_two_group_service import reader_snapshot
    old = reader_snapshot()
    from runtime import records

    save(
        output / 'inputs.json',
        dict(
            freeBytesBefore=free_before,
            projectedBytes=projected,
            minFreeBytes=SPACE_FLOOR,
            enforcedBudget=OUTPUT_BUDGET,
            scope='record service only; measured input replay; zero new demonstrations',
            sources=list(map(str, sources)),
            lanes=count,
            shards=args.shards,
            readerSnapshot=str(old),
            recorderModule=str(Path(records.__file__).resolve()),
            videoEncoderThreads=1,
        ),
    )
    reader_cmd = [sys.executable, '-BP', str(Path(__file__).resolve()), '--read', str(output)]
    reader_env = {**os.environ, 'PYTHONPATH': str(old), 'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1'}
    with (output / 'concurrent-reader.jsonl').open('x') as log, subprocess.Popen(
        reader_cmd + ['--background'], stdin=subprocess.PIPE, stdout=log, env=reader_env, text=True
    ) as bg:
        issued = 0
        cycles = [0] * args.shards
        width = count // args.shards
        last_logged = 0
        began = None

        def progress(index, cycle, stamp):
            nonlocal issued, last_logged
            assert cycle == cycles[index] + 1
            cycles[index] = cycle
            while issued < sum(cycles) * width // CYCLES:
                bg.stdin.write(str(sources[issued % len(sources)]) + '\n')
                bg.stdin.flush()
                issued += 1
            low = min(cycles)
            if low // 100 > last_logged // 100 or low == CYCLES:
                print(json.dumps(dict(committedPerLane=low, wall=stamp - began)), flush=True)
                last_logged = low

        def start_clock():
            nonlocal began
            began = time.monotonic()

        try:
            if args.shards == 1:
                stats = [
                    record_lanes(
                        root, output, range(count), start_clock, lambda cycle, t: progress(0, cycle, t)
                    )
                ]
            else:
                meminfo = Path('/proc/meminfo').read_text().splitlines()
                available_kib = int(next(s for s in meminfo if s.startswith('MemAvailable:')).split()[1])
                if available_kib < 16 * 1024 ** 2:
                    raise OSError('insufficient memory for isolated preparation shards')
                ctx = multiprocessing.get_context('spawn')
                events = ctx.Queue()
                gate = ctx.Event()
                barrier = ctx.Barrier(args.shards)
                processes = []
                outcomes = {}
                ready = set()
                try:
                    for i in range(args.shards):
                        worker = ctx.Process(
                            target=shard,
                            args=(i, root, output, range(i * width, (i + 1) * width), events, gate, barrier),
                        )
                        worker.start()
                        processes.append(worker)
                    while len(outcomes) < args.shards:
                        try:
                            kind, i, value = events.get(timeout=2)
                        except Empty:
                            if any(p.exitcode not in (None, 0) for p in processes):
                                raise RuntimeError('preparation process exited unexpectedly')
                            continue
                        if kind == 'error':
                            raise RuntimeError(value)
                        if kind == 'ready':
                            ready.add(i)
                            if len(ready) == args.shards:
                                start_clock()
                                gate.set()
                        elif kind == 'progress':
                            progress(i, *value)
                        elif kind == 'done':
                            outcomes[i] = value
                    for worker in processes:
                        worker.join()
                        if worker.exitcode:
                            raise RuntimeError('preparation process failed')
                    stats = [outcomes[i] for i in range(args.shards)]
                finally:
                    barrier.abort()
                    gate.set()
                    for worker in processes:
                        if worker.is_alive():
                            worker.terminate()
                        worker.join()
                    events.close()
            assert issued == count and min(cycles) == CYCLES
        finally:
            bg.stdin.close()
        if bg.wait() != 0:
            raise RuntimeError('concurrent frozen reader failed')
    with (output / 'final-reader.jsonl').open('x') as log:
        subprocess.run(reader_cmd, stdout=log, env=reader_env, check=True)
    finish = time.monotonic()

    def receipts(file):
        rows = [json.loads(line) for line in (output / file).read_text().splitlines()]
        assert len(rows) == count + 1 and sum(row['cycles'] for row in rows[:-1]) == count * CYCLES
        return rows

    concurrent = receipts('concurrent-reader.jsonl')
    final = receipts('final-reader.jsonl')
    allocated_bytes = allocated(output)
    assert allocated_bytes <= OUTPUT_BUDGET
    commit_end = max(r['end'] for r in stats)
    sealed = max(r['sealed'] for r in stats)
    save(
        output / 'result.json',
        dict(
            allocatedBytesBeforeReclaim=allocated_bytes,
            lanes=count,
            shards=args.shards,
            cyclesPerLane=CYCLES,
            workloadSteps=count * CYCLES,
            newPhysicsSteps=0,
            activeSeconds=commit_end - began,
            activeStepsPerSecond=count * CYCLES / (commit_end - began),
            setupSeconds=began - start,
            sealSeconds=sealed - commit_end,
            throughOldReaderSeconds=finish - start,
            throughOldReaderStepsPerSecond=count * CYCLES / (finish - start),
            workerStats=stats,
            coReaderEpisodes=len(concurrent) - 1,
            independentReadSeconds=final[-1]['readerSeconds'],
            images=sum(r['frames'] for r in final[:-1]),
            videos=sum(len(r['videos']) for r in final[:-1]),
            rawBytes=sum(r['rawBytes'] for r in final[:-1]),
        ),
    )
    for i in range(len(sources), count):
        path = output / 'episodes' / f'lane-{i:02}'
        assert path.resolve() == path and path.parent == output / 'episodes' and not path.is_symlink()
        shutil.rmtree(path)
    save(output / 'retained.json', dict(lanes=list(range(len(sources))), allocatedBytes=allocated(output)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--read', type=Path)
    parser.add_argument('--background', action='store_true')
    parser.add_argument('--lanes', type=int, choices=[8, 16, 32], default=32)
    parser.add_argument('--shards', type=int, choices=(1, 2, 4), default=1)
    args = parser.parse_args()
    if args.read:
        reader(args.read, args.background)
    elif args.root and args.output:
        run(args)
    else:
        parser.error('supply --root and --output for a recording trial, or --read for a frozen reader')
