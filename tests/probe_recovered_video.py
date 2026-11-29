"""Rebuild and compare video products for the two-group recovery qualification."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


def video_hash(path):
    stream = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-threads', '1', '-count_frames', '-select_streams', 'v:0',
        '-show_entries', 'stream=codec_name,width,height,r_frame_rate,nb_read_frames', '-of', 'json', str(path)
    ]))['streams'][0]
    if (stream['codec_name'], stream['width'], stream['height'], stream['r_frame_rate'],
            stream['nb_read_frames']) != ('h264', 160, 120, '5/1', '102'):
        raise ValueError(f'unexpected qualification video format: {path}')
    return subprocess.check_output(['ffmpeg', '-v', 'error', '-threads', '1', '-i', str(path),
        '-map', '0:v:0', '-pix_fmt', 'rgb24', '-threads', '1', '-f', 'hash', '-hash', 'sha256', 'pipe:1'],
        text=True).strip()


def recovered_frames(directory):
    index = json.loads((directory/'records.json').read_bytes())
    if index['status'] != 'completed' or index['committedCycles'] != 1014:
        raise ValueError('expected a completed qualification episode')
    frames = {}
    def add(truth):
        for camera, frame in truth['cameraFrames'].items():
            key = camera, frame['frameIndex']
            value = frame['path'], frame['sha256']
            if frames.setdefault(key, value) != value:
                raise ValueError('conflicting frame identity')
    add(index['initialSnapshot']['truth'])
    with (directory/'transitions.jsonl').open('rb') as raw:
        count = 0
        for line in raw:
            add(json.loads(line)['truthAfter'])
            count += 1
        if count != index['committedCycles'] or raw.tell() != index['committedBytes']:
            raise ValueError('uncommitted or incomplete trajectory')
    if len(frames) != 204:
        raise ValueError('unexpected number of qualification frames')
    return index['recording']['cameras'], frames


def recover_lane(root, number):
    import imageio.v2 as imageio
    import numpy as np
    from PIL import Image
    lane = f'lane-{number:02}'
    directory = root/'recovery/episodes'/lane
    cameras, frames = recovered_frames(directory)
    target = directory/'videos'
    target.mkdir(exist_ok=True)
    if target.is_symlink() or target.resolve().parent != directory:
        raise ValueError('unexpected recovery output path')
    result = {}
    for spec in cameras:
        camera = spec['cameraId']
        if camera not in ('overview', 'setup_observer') or spec['rateHz'] != 5:
            raise ValueError('unexpected qualification camera')
        path = target/(camera+'.mp4')
        expected = video_hash(root/'sustained/episodes'/lane/'videos'/path.name)
        if path.is_symlink():
            raise ValueError('unexpected video symlink')
        if not path.exists():
            with tempfile.TemporaryDirectory(dir=target) as temp:
                candidate = Path(temp)/path.name
                with imageio.get_writer(str(candidate), fps=5, codec='libx264', quality=7,
                        macro_block_size=1, output_params=['-threads', '1']) as writer:
                    for i in range(102):
                        ref, digest = frames[camera, i]
                        image_path = directory/ref
                        if image_path.resolve() != image_path or not image_path.is_relative_to(directory/'frames'):
                            raise ValueError('frame path outside recovery frames')
                        if hashlib.sha256(image_path.read_bytes()).hexdigest() != digest:
                            raise ValueError('source PNG digest mismatch')
                        with Image.open(image_path) as image:
                            writer.append_data(np.asarray(image.convert('RGB')))
                if video_hash(candidate) != expected:
                    raise ValueError('rebuilt video differs from uninterrupted output')
                with candidate.open('rb') as handle:
                    os.fsync(handle.fileno())
                try:
                    os.link(candidate, path)
                except FileExistsError:
                    pass  # A concurrent recovery won. Check its complete product below.
        if video_hash(path) != expected:
            raise ValueError('existing recovered video differs from the reference')
        result[camera] = expected
    return {'lane': lane, 'videos': result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--lane', type=int, choices=range(64))
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if root.parent.name != 'verification' or not root.name.startswith('pipeline-two-') or not (root/'recovery/result.json').is_file():
        parser.error('expected a completed two-group recovery qualification')
    with ThreadPoolExecutor(4) as pool:
        for result in pool.map(lambda i: recover_lane(root, i), range(64) if args.lane is None else [args.lane]):
            print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
