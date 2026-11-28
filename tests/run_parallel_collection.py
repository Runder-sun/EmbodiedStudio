"""Launch one isolated collection qualification on the benchmark GPU with shared memory admission."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from runtime.gpu_reservation import WorkerMemorySamples, process_lease, reserve_gpu
from runtime.jobs import _token


def run(args):
    from runtime.scene import valid_id
    valid_id(args.project)
    valid_id(args.episode)
    if args.archive_episodes:
        if args.record or args.optics_only or len(args.archive_episodes) != args.lanes or args.archive_episodes[0] != args.episode:
            raise ValueError('pass one archived episode per lane, beginning with the reference episode, without recording')
        for eid in args.archive_episodes:valid_id(eid)
        if len(set(args.archive_episodes)) != args.lanes:
            raise ValueError('the archived reference episodes must be distinct')
    root = args.configured_root.resolve()
    directory = args.output.resolve()
    if not directory.parent.is_relative_to(root/'verification'):
        raise ValueError('write this system qualification in a new directory under verification')
    directory.mkdir(parents=True, exist_ok=False)
    device = {'index': args.gpu_index, 'uuid': args.gpu_uuid}
    script = Path(__file__).with_name('probe_parallel_joints.py').resolve()
    snapshot = script.parent.parent
    result_dir = directory/'episodes'
    kit_root = args.kit_root.resolve() if args.kit_root else directory.parent/'kit'
    if not kit_root.is_relative_to(root/'verification'):
        raise ValueError('use a verification Kit root')
    command = [sys.executable, '-BP', str(script), str(args.input_root.resolve()), args.project, args.episode,
               str(args.lanes), str(result_dir), '--portable', '--portable-root', str(kit_root)]
    if args.spaced_control:
        command.append('--spaced-control')
    if args.archive_episodes:
        command.append('--archive-episodes='+','.join(args.archive_episodes))
    if args.record or args.optics_only:
        command.extend(['--record-batch' if args.record else '--optics-only', '--/renderer/scenePartitioning/enabled=true'])
    started = time.monotonic()
    with reserve_gpu(root, device, args.peak_mib, legacy_barrier=True) as lease:
        admitted = time.monotonic()
        environment = {**os.environ, 'PYTHONPATH':str(snapshot), 'PYTHONNOUSERSITE':'1',
                       'PYTHONDONTWRITEBYTECODE':'1', 'CUDA_VISIBLE_DEVICES':device['uuid'],
                       'SCENEAGENT_GPU':str(device['index']), 'CUDA_DEVICE_ORDER':'PCI_BUS_ID', 'OMNI_KIT_ACCEPT_EULA':'YES'}
        with (directory/'kit.log').open('xb') as log:
            child = subprocess.Popen(command, cwd=directory, stdout=log, stderr=subprocess.STDOUT,
                                     **lease.child_options(environment))
            sampler = WorkerMemorySamples(directory, {'device':device,'operation':'qualification'}, snapshot,
                                          'native', args.peak_mib, {'pid':child.pid,'processToken':_token(child.pid)})
            sampler.thread.start()
            try:
                code = child.wait()
            finally:
                sampler.close()
        while any(process_lease(p.name)==lease.id for p in Path('/proc').iterdir() if p.name.isdecimal()):
            time.sleep(1)
        lease.finished = True
    finished = time.monotonic()
    result = {'exitCode':code, 'readyThroughExitSeconds':finished-started, 'admissionSeconds':admitted-started,
              'spawnThroughExitSeconds':finished-admitted,'verificationOnly':True,'device':device,
              'reservedMiB':args.peak_mib, 'sourceEpisode':args.episode, 'lanes':args.lanes,
              'probeSHA256':hashlib.sha256(script.read_bytes()).hexdigest()}
    if code == 0:
        result['collection'] = json.loads((result_dir/'result.json').read_bytes())
    (directory/'qualification.json').write_text(json.dumps(result, indent=2))
    return code


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--configured-root', required=True, type=Path)
    parser.add_argument('--input-root', required=True, type=Path)
    parser.add_argument('--project', required=True)
    parser.add_argument('--episode', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--kit-root', type=Path, help='reuse an idle verification cache on the same SDK and GPU')
    parser.add_argument('--spaced-control', action='store_true', help='diagnostic 20 m displacement comparison')
    parser.add_argument('--gpu-index', required=True, type=int)
    parser.add_argument('--gpu-uuid', required=True)
    parser.add_argument('--peak-mib', required=True, type=int)
    parser.add_argument('--lanes', required=True, type=int, choices=(1, 2, 4))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--record', action='store_true')
    mode.add_argument('--optics-only', action='store_true')
    parser.add_argument('--archive-episodes', nargs='+', help='compare archived actions and actual state, without publishing training data')
    sys.exit(run(parser.parse_args()))
