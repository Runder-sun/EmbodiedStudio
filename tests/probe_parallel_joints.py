"""SYSTEM_VERIFICATION_ONLY. Independent live feedback on copies of a frozen dual-arm stage.

This measures physical execution and joint routing. It emits diagnostic joint samples;
it never publishes demonstrations or substitutes for an RGB/score/consumer run.
Run inside a unique verification directory with the project GPU reservation already held.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import traceback

import numpy as np

from runtime import simulation as sim
from runtime.batched_joints import JointBatch
from runtime.batched_camera import share_static_lights
from runtime.records import validate_publication


def read(path):
    return json.loads(path.read_bytes())


def physical_probe(root, project, episode, count, output, *, record=False, business=None, optics=False, coincident=True):
    if not os.environ.get('SCENEAGENT_GPU_MEMORY_LEASE'):
        raise ValueError('verify inside a reserved GPU worker')
    ep = root/'projects'/project/'episodes'/episode
    manifest = read(ep/'manifest.json')
    validate_publication(manifest, root)
    revision = root/'projects'/project/'revisions'/manifest['revision']
    if business:
        if manifest.get('robotSetupRef'):
            raise ValueError('archive comparison expects a self-contained frozen revision')
        env = read(revision/'manifest.json')
        validate_publication(env, root)
    else:
        setup = (root/manifest['robotSetupRef']).parent
        env = read(setup/'manifest.json')['environment']
    io = env['io']
    clock = io['clock']
    steps = read(ep/'records.json')['committedCycles']
    if not business and (clock != {'physicsRateHz': 200, 'controlRateHz': 50} or steps != 1014):
        raise ValueError('verification input differs from the frozen long benchmark')
    output.mkdir(exist_ok=False)
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        if business:
            view = revision
        else:
            view = Path(temporary)/'source'
            shutil.copytree(setup, view)
            shutil.copytree(revision, view/'base')
        for name, expected in {**env['assets'], **env['frozenArtifactDigests']}.items():
            if sim._digest(view/name) != expected:
                raise ValueError('input changed: '+name)
        source = view/env['compiled']['usd']
        if sim._digest(source) != env['compiled']['frozenUsdSha256']:
            raise ValueError('USD digest changed')
        sim._ensure_app()
        from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdPhysics
        import warp as wp
        from isaacsim.core.cloner import Cloner
        from isaacsim.core.experimental.prims import Articulation, RigidPrim
        from isaacsim.core.experimental.utils import app as app_utils
        from isaacsim.core.experimental.utils.backend import use_backend
        from isaacsim.core.simulation_manager import SimulationManager as Sim
        original = Usd.Stage.Open(str(source))
        scenes = [p for p in original.Traverse() if p.IsA(UsdPhysics.Scene)]
        if len(scenes) != 1 or not str(scenes[0].GetPath()).startswith('/World/'):
            raise ValueError('expected one physical scene inside frozen world')
        solver = str(scenes[0].GetPath())
        path = Path(temporary)/'batch.usda'
        stage = Usd.Stage.CreateNew(str(path))
        UsdGeom.SetStageUpAxis(stage, UsdGeom.GetStageUpAxis(original))
        UsdGeom.SetStageMetersPerUnit(stage, UsdGeom.GetStageMetersPerUnit(original))
        stage.SetDefaultPrim(UsdGeom.Xform.Define(stage, '/World').GetPrim())
        stage.OverridePrim('/World/PhysicsScene').GetReferences().AddReference(str(source), solver)
        domes = [str(p.GetPath()) for p in original.Traverse() if p.IsA(UsdLux.DomeLight)] if record or optics else []
        if record or optics:
            import carb
            if not carb.settings.get_settings().get_as_bool('/renderer/scenePartitioning/enabled'):
                raise RuntimeError('camera isolation requires RTX scene partitioning')
            if any(p.GetAttribute(key) and p.GetAttribute(key).HasAuthoredValueOpinion()
                   for p in original.Traverse() for key in ('primvars:omni:scenePartition', 'omni:scenePartition')):
                raise ValueError('existing scene partitions require a separate composition check')
        shared_lights = share_static_lights(stage,original,source) if (record or optics) and coincident else []
        lanes = ['/World/envs/env_'+str(i) for i in range(count)]
        origins = [[0 if coincident else 20*i, 0, 0] for i in range(count)]
        for i, lane in enumerate(lanes):
            prim = UsdGeom.Xform.Define(stage, lane)
            prim.GetPrim().GetReferences().AddReference(str(source), '/World')
            prim.AddTranslateOp(opSuffix='testOffset').Set(Gf.Vec3d(*origins[i]))
            stage.OverridePrim(lane+solver[len('/World'):]).SetActive(False)
            if record or optics:
                token = 'episode_'+str(i)
                UsdGeom.PrimvarsAPI(prim).CreatePrimvar('omni:scenePartition', Sdf.ValueTypeNames.Token).Set(token)
                for camera in env['compiled']['recordingCameras'][env['tasks'][0]['id']].values():
                    camera_prim = stage.OverridePrim(lane+camera['primPath'][len('/World'):])
                    camera_prim.CreateAttribute('omni:scenePartition', Sdf.ValueTypeNames.Token).Set(token)
                # Dome lighting is global on this renderer. Keep exactly one unchanged source dome.
                for light in shared_lights or (domes if i else []):
                    stage.OverridePrim(lane+light[len('/World'):]).SetActive(False)
        stage.GetRootLayer().Save()
        del stage, original, scenes
        stage = sim._setup_native_stage(path, clock)
        Cloner().filter_collisions('/World/PhysicsScene', '/World/collisionGroups', lanes)
        batches = {}
        native_roots = {}
        with wp.ScopedDevice('cpu'), use_backend('usd', raise_on_unsupported=True, raise_on_fallback=True):
            for port, spec in io['ports'].items():
                binding = spec['source']
                if binding['primitive'] != 'joint_position':
                    raise ValueError('diagnostic expects frozen position drives')
                roots = []
                for lane in lanes:
                    prim = stage.GetPrimAtPath(lane+binding['path'][len('/World'):])
                    matches = [str(p.GetPath()) for p in Usd.PrimRange(prim) if p.HasAPI(UsdPhysics.ArticulationRootAPI)]
                    if len(matches) != 1:
                        raise ValueError('ambiguous frozen articulation')
                    roots.append(matches[0])
                # Deliberately request a different SDK row order than our policy order.
                source_path = binding['path']
                if source_path not in native_roots:
                    native_roots[source_path] = Articulation(list(reversed(roots)), reset_xform_op_properties=False), roots
                art, roots = native_roots[source_path]
                batches[port] = JointBatch(art, roots, binding['joints'])
            if business:
                from tests.probe_parallel_archive import archive_readers
                observe = archive_readers(io, lanes, native_roots, RigidPrim, origins)
        app_utils.play(commit=True)
        try:
            if optics:
                from tests.probe_parallel_recording import optical_control_only
                return {**optical_control_only(stage, lanes, env, view, ep, output),
                        'sharedWorldLights':shared_lights, 'episodeOrigins':origins}
            if business:
                from tests.probe_parallel_archive import replay
                with use_backend('tensor', raise_on_unsupported=True, raise_on_fallback=True):
                    return {**replay(root, project, manifest['revision'], business, io, Sim, batches, observe),
                            'episodeOrigins':origins}
            if record:
                from tests.probe_parallel_recording import record_episodes
                return {**record_episodes(Sim, stage, batches, lanes, env, view, ep, root, steps, output),
                        'sharedWorldLights':shared_lights, 'episodeOrigins':origins}
            with use_backend('tensor', raise_on_unsupported=True, raise_on_fallback=True):
                return collect(Sim, batches, count, steps, output)
        finally:
            sim._close_stage()


def collect(manager, batches, count, steps, output):
    from contextlib import ExitStack
    if not all(batch.view.is_physics_tensor_entity_valid() for batch in batches.values()):
        raise ValueError('invalid physical joint handle')
    initial = {port: batch.read('joint_positions') for port, batch in batches.items()}
    current = {port: rows.copy() for port, rows in initial.items()}
    start_tick = manager.get_num_physics_steps()
    started = time.monotonic()
    with ExitStack() as stack:
        logs = [stack.enter_context((output/f'joint-probe-{i}.jsonl').open('x')) for i in range(count)]
        for cycle in range(steps):
            sent = {}
            for port, batch in batches.items():
                # Four diagnostic position servos, each using only its own latest measured q.
                # Lane sign and amplitude intentionally differ to expose swapped tensor rows.
                goals = initial[port].copy()
                for i in range(count):
                    offset = (-1 if i % 2 else 1) * .012 * (1+i//2) * min((cycle+1)/8, 1)
                    goals[i, 0] = current[port][i, 0] + .5*(initial[port][i, 0]+offset-current[port][i, 0])
                sent[port] = batch.write('joint_position', goals)
            samples = [[] for _ in logs]
            for substep in range(4):
                manager.step(steps=1, update_fabric=False)
                tick = manager.get_num_physics_steps()-start_tick
                if tick != 4*cycle+substep+1:
                    raise ValueError('shared clock advanced by an unexpected number of ticks')
                rows = {}
                for port, batch in batches.items():
                    current[port] = batch.read('joint_positions')
                    rows[port] = (current[port], batch.read('joint_velocities'), batch.read('joint_position_targets'))
                for i in range(count):
                    samples[i].append({'tick': tick, 'ports': {port: [x[i].tolist() for x in values]
                                                               for port, values in rows.items()}})
            for i, log in enumerate(logs):
                json.dump({'cycle': cycle, 'target': {port: values[i].tolist() for port, values in sent.items()},
                           'samples': samples[i]}, log, separators=(',', ':'), allow_nan=False)
                log.write('\n')
    wall = time.monotonic()-started
    motion = {port: (values[:,0]-initial[port][:,0]).tolist() for port, values in current.items()}
    for delta in motion.values():
        if not all((1 if i % 2 == 0 else -1)*value > .004 for i, value in enumerate(delta)):
            raise ValueError('actual physical response did not follow the independent feedback laws')
        if len({round(value, 3) for value in delta}) != count:
            raise ValueError('independent lanes did not separate physically')
    digests = [hashlib.sha256((output/f'joint-probe-{i}.jsonl').read_bytes()).hexdigest() for i in range(count)]
    return dict(scope='isolated native physics and diagnostic feedback only', lanes=count, cyclesPerLane=steps,
                physicsTicks=manager.get_num_physics_steps()-start_tick, seconds=wall, stepsPerSecond=count*steps/wall,
                jointDisplacements=motion, perLaneRawDigest=digests)


if __name__ == '__main__':
    try:
        root, project, episode, count, folder = sys.argv[1:6]
        folder = Path(folder)
        business = next((v.split('=',1)[1].split(',') for v in sys.argv if v.startswith('--archive-episodes=')), None)
        report = physical_probe(Path(root), project, episode, int(count), folder,
                                record='--record-batch' in sys.argv, business=business, optics='--optics-only' in sys.argv,
                                coincident='--spaced-control' not in sys.argv)
        (folder/'result.json').write_text(json.dumps(report, indent=2))
    except BaseException:
        traceback.print_exc()
        sim.shutdown(1)
        raise
    sim.shutdown(0)
