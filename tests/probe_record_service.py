"""System verification only. Replay frozen physical measurements through the real recording service.

No physics, rendering, policy execution, or dataset publication takes place here.
Run under the recording snapshot; --read uses a separate frozen training interpreter.
"""
from dataclasses import dataclass
from pathlib import Path
import argparse
import gc
import hashlib
import io
import json
import os
import subprocess
import sys
import time


CYCLES = 1014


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


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Validate a recording using the frozen training reader.')
    parser.add_argument('--read', type=Path, required=True)
    parser.add_argument('--background', action='store_true')
    args = parser.parse_args()
    reader(args.read, args.background)
