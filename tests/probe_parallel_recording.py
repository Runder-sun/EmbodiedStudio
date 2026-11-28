"""SYSTEM_VERIFICATION_ONLY. Exercise real isolated policies, scoring, cameras and the raw training reader.

The input is the published dual-arm clock fixture. No production receipts are created.
This path supports its fixed world cameras, joint-only observations and equal episode lengths.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from dataclasses import asdict
import json
import time

import numpy as np

from runtime import simulation as sim, worker
from runtime.records import Recorder, load_batch
from runtime.robot import native_control_action, native_control_cycles
from runtime.policy_batch import run_policy_batch
from runtime.batched_joints import sample_streams
from runtime.scene import Task, World


# Isolated scientific controls for the qualification only. Lane zero runs the original source untouched.
_FEEDBACK = """
def run(env, task):
    contract = env.open()['io']
    observed = env.observe()['streams']
    positions = {port: next(name for name, stream in contract['streams'].items()
        if stream['source']['reader']=='joint_positions' and stream['source']['path']==spec['source']['path']
        and stream['source']['joints']==spec['source']['joints']) for port,spec in contract['ports'].items()}
    initial = {port:list(observed[name]) for port,name in positions.items()}
    for cycle in range(1050):
        target = {port:list(q) for port,q in initial.items()}
        for port,name in positions.items():
            current = observed[name][0]
            target[port][0] = current + .5*(initial[port][0]+OFFSET*min((cycle+1)/8.,1.)-current)
        sample = env.step(target, .02)
        if sample['terminated'] or sample['truncated']:return
        observed = sample['streams']
    raise ValueError('qualification rubric never terminated')
"""


class RecordingLane(sim.Environment):
    def __init__(self, stage, namespace, index, env, view, task, directory, world):
        self.stage = stage
        import omni.usd
        self.stage_id = int(omni.usd.get_context().get_stage_id())
        self.world, self.task, self.directory = world, task, directory
        self.directory.mkdir()
        self.source_directory, self.resource_refs = view, deepcopy(env['resources'])
        self.io, self.recording = deepcopy(env['io']), deepcopy(task.recording)
        self.physics_rate, self.control_rate, self.substeps = 200, 50, 4
        self.physical_seconds = task.execution['physicalSeconds']
        self.steps, self._failed, self._closed, self.record = 0, None, False, True
        clock = sim._physical_clock(self)
        self._step_origin = clock['absolutePhysicsStep']
        self.time_origin = self._simulation_time = clock['simulationTime']
        self._sample_times = {self.time_origin: 0}
        self._stream_cache, self._published_frames = {}, {}
        self.sensor_directory = directory/'policy-sensors'
        self.frames, self.camera_resources, self.camera_failures, self.latest_camera_frames = [], {}, {}, {}
        self.camera_specs = deepcopy(env['compiled']['recordingCameras'][task.id])
        self.camera_epoch, self.primary_camera_id = 1, self.recording['primaryCameraId']
        self.namespace, self.index = namespace, index
        transform = sim._usd_world(stage, namespace)
        if not np.allclose(transform[:3,:3], np.eye(3), atol=1e-9, rtol=0):
            raise ValueError('batch frame projection requires translation-only environment roots')
        self.offset = transform[:3,3].copy()
        self.recorder = None
        self.active_targets = {}

    def prepare_cameras(self):
        for spec in self.camera_specs.values():
            if spec['frame'] != 'world' or not spec['primPath'].startswith('/World/'):
                raise ValueError('fixture expects frozen world cameras')
            spec['primPath'] = self.namespace+spec['primPath'][len('/World'):]
            shifted = np.array(spec['worldFromCamera'], dtype=float)
            shifted[:3,3] += self.offset
            spec['worldFromCamera'] = shifted.tolist()
            sim._verify_native_camera(self.stage, spec, self.control_rate)

    def bind_cameras(self, resources):
        import imageio.v2 as imageio
        for name, spec in self.camera_specs.items():
            resource = self.camera_resources[name] = resources[spec['primPath']]
            if spec['video']:
                video = self.directory/'videos'/(name+'.mp4')
                video.parent.mkdir(exist_ok=True)
                resource['writer'] = imageio.get_writer(str(video), fps=spec['rateHz'],
                    codec='libx264', quality=7, macro_block_size=1)

        sim.atomic_json(self.directory/'batch-camera-bindings.json', {
            'namespace':self.namespace, 'episodeTranslation':self.offset.tolist(), 'physicalStageId':self.stage_id,
            'cameras':{name:{'nativePrimPath':spec['primPath'], 'episodePrimPath':'/World'+spec['primPath'][len(self.namespace):],
                'renderProduct':self.camera_resources[name]['product'], 'tileIndex':self.camera_resources[name]['tileIndex']}
                for name,spec in self.camera_specs.items()}})

    def _save_camera_batch(self, samples):
        for frame, _, _ in samples:
            pose = np.array(frame['worldFromCamera'])
            pose[:3,3] -= self.offset
            name = frame['cameraId']
            if not np.allclose(pose, self.camera_specs[name]['worldFromCamera'], atol=1e-6, rtol=0):
                raise ValueError('native camera pose differs in the episode coordinate system')
            frame['worldFromCamera'] = pose.tolist()
            frame.pop('renderTileIndex', None)  # Exact tile and prim bindings are constant across the episode.
            frame['cameraPrimPath'] = '/World'+frame['cameraPrimPath'][len(self.namespace):]
        super()._save_camera_batch(samples)

    def _observe_raw(self, task=None, truth=False, *, fresh=False, substep=False):
        if fresh:
            self.values = self.read_native()
        return super()._observe_raw(task, truth, fresh=fresh, substep=substep)

    def _read_source(self, source, *, cache=None):
        return self.values[(source['reader'], source['path'], tuple(source['joints']))][self.index]

    def step(self, action, seconds=None):
        if native_control_cycles(seconds, self.io['clock'], self.time, self.physical_seconds) != 1:
            raise ValueError('this lockstep verification expects one control cycle per policy call')
        cmd = native_control_action(action, self.io, self.active_targets)
        if set(cmd) != set(self.io['ports']):
            raise ValueError('dual-arm qualification requires both live commands')
        return self.submit(cmd)


def record_episodes(manager, stage, batches, namespaces, env, view, ep, root, steps, output):
    task = Task(**env['tasks'][0])
    world = World.restore(json.loads((view/'base/scene.json').read_bytes()))
    manifest = json.loads((ep/'manifest.json').read_bytes())
    behavior = root/manifest['behaviorRef']
    policy = json.loads(behavior.read_bytes())
    source = (behavior.parent/policy['sourceRef']).read_text()
    if worker.digest(behavior.parent/policy['sourceRef']) != policy['sourceDigest'] or policy['helperDigests']:
        raise ValueError('fixture policy source differs from its published digest')
    rubric = manifest['rubric']
    grade = {**rubric, 'sourceFiles': {rubric['sourceRef']: (view/'base'/rubric['sourceRef']).read_text()}}
    lanes = [RecordingLane(stage, path, i, env, view, task, output/('lane-'+str(i)), world)
             for i, path in enumerate(namespaces)]
    count = len(lanes)
    start = time.monotonic()
    phase = {'physics':0., 'camera':0., 'commit':0., 'policyWait':0.}
    ticks = manager.get_num_physics_steps()
    def policy_run(index, submit):
        lane = lanes[index]
        lane.submit = submit
        entry = policy['sourceRef'] if index == 0 else 'feedback.py'
        program = source if index == 0 else _FEEDBACK.replace('OFFSET', str([0, -.012, .024, -.024][index]))
        (lane.directory/'system-verification-policy.py').write_text(program)
        return worker.run_controller(lane, task, program, 'expert', max_seconds=600,
            source_files={entry:program}, source_ref=entry)

    with ExitStack() as cleanup:
        from runtime.batched_camera import tiled_resources
        for lane in lanes:
            lane.prepare_cameras()
        resources = cleanup.enter_context(tiled_resources(stage,
            [spec for lane in lanes for spec in lane.camera_specs.values()], lanes[0].control_rate))
        for lane in lanes:
            cleanup.callback(lane._close_camera_resources, invalidate_sensor=True)
            lane.read_native = lambda: sample_streams(batches, env['io'])
            lane.bind_cameras(resources)
        def update():
            current = sample_streams(batches, env['io'])
            for lane in lanes:
                lane.values = current
        update()
        sim.capture_frames(lanes)
        for lane in lanes:
            session = worker.RubricSession(task, grade, max_seconds=600, record_root=lane.directory)
            cleanup.callback(session.close)
            lane.recorder = Recorder(lane.directory, io=lane.io, recording=lane.recording, task=asdict(task), pack_small_arrays=True)
            cleanup.callback(lambda lane=lane: lane.recorder.close('completed' if lane.recorder.index.get('terminated') else 'interrupted'))
            lane.active_targets = {port: batch.read('joint_position_targets')[lane.index].tolist() for port,batch in batches.items()}
            lane.recorder.begin({'observation':lane._observe_raw(task), 'truth':lane._observe_raw(truth=True)}, session)
            lane._publish_policy_frames()
        from tests.probe_commit_timing import CommitTiming
        timing = CommitTiming()
        timing.install(cleanup)
        def publish():
            for lane in lanes:
                lane._publish_policy_frames()
        with ThreadPoolExecutor(count) as writers:
            cycle = 0
            last_commit = time.monotonic()
            def advance(commands):
                nonlocal cycle, last_commit
                if len(commands) != count or cycle >= steps:
                    raise ValueError('qualification requires every requested full-length trajectory')
                phase['policyWait'] += time.monotonic()-last_commit
                before = [(lane._observe_raw(task), lane._observe_raw(truth=True)) for lane in lanes]
                executed = [{} for lane in lanes]
                for port, batch in batches.items():
                    arr = np.asarray([commands[i][port] for i in range(count)], dtype=env['io']['ports'][port]['dtype'])
                    rows = batch.write('joint_position', arr)
                    for i, lane in enumerate(lanes):
                        executed[i][port] = rows[i].tolist()
                        lane.active_targets[port] = executed[i][port]
                samples = [[] for lane in lanes]
                for substep in range(4):
                    t = time.monotonic()
                    manager.step(steps=1, update_fabric=False)
                    phase['physics'] += time.monotonic()-t
                    update()
                    for lane, history in zip(lanes, samples):
                        clock = lane._clock()
                        if clock['physicsStep'] != 4*cycle+substep+1:
                            raise RuntimeError('recorded physical substep differs')
                        lane.steps = clock['physicsStep']
                        lane._sample_times = {clock['simulationTime']: lane.steps}
                        history.append(lane._observe_raw(truth=True, substep=True))
                t = time.monotonic()
                sim.capture_frames(lanes)
                phase['camera'] += time.monotonic()-t
                requests = []
                for i,lane in enumerate(lanes):
                    requests.append((lane.recorder,dict(before=before[i][0],truth_before=before[i][1],
                        target_action=commands[i],executed_action=executed[i],after=lane._observe_raw(task),
                        truth_after=lane._observe_raw(truth=True),physical_steps=4,physical_samples=samples[i],
                        truncated=lane.time>=lane.physical_seconds-1e-9)))
                phase['commit'] += timing.commit(writers, requests, publish)
                cycle += 1
                last_commit = time.monotonic()
                return {i: lane.observe(task) for i, lane in enumerate(lanes)}
            controls = run_policy_batch(count, policy_run, advance)
    duration = time.monotonic()-start
    if manager.get_num_physics_steps()-ticks != 4*steps:
        raise RuntimeError('unexpected shared physical clock after collection')
    results = []
    for lane, control in zip(lanes, controls):
        batch = load_batch(lane.directory, io=env['io'])
        if not (batch['controlCycles']==steps and batch['physicalSteps']==4*steps and
                batch['lastResult']['success'] and batch['terminated'] and not batch['uncommittedTail'] and
                control['isolated'] and control['actionCalls']==steps and len(lane.frames)==204):
            raise ValueError('recorded dataset or isolated policy did not complete')
        results.append(dict(control=control,cycles=steps,frames=len(lane.frames),raw=worker.digest(lane.directory/'transitions.jsonl')))
        del batch
    read_finished = time.monotonic()
    result = dict(scope='system-only actual policy and recording verification',lanes=count,cyclesPerLane=steps,
                  seconds=duration,stepsPerSecond=count*steps/duration,throughConsumerSeconds=read_finished-start,
                  separateStageSeconds=phase,commitTiming=timing.result(),consumers=results)
    # Optical experiments have their own entry point and receipt, independent of sealed training data.
    return result


def check_camera_partition(stage, lanes, *, index=0, camera_name=None, resources=None):
    """At a fixed terminal tick, place the same visual witness in a foreign, then local partition."""
    from pxr import Gf, Sdf, Usd, UsdGeom
    import omni.replicator.core as rep
    from runtime.batched_camera import tiled_resources
    lane = lanes[index]
    name = camera_name or lane.primary_camera_id
    specs = [dict(spec, worldFromCamera=sim._usd_world(stage,spec['primPath']).tolist())
             for item in lanes for spec in item.camera_specs.values()]
    spec = next(s for s in specs if s['primPath']==lane.camera_specs[name]['primPath'])
    pose = np.asarray(spec['worldFromCamera'])
    position = pose @ np.array([0., 0., -.35, 1.])
    tick = lane._clock()
    path = lanes[(index+1)%len(lanes)].namespace+'/qualificationOnlyOpticalWitness'
    if stage.GetPrimAtPath(path):
        raise ValueError('optical witness path already exists')
    source = tiled_resources(stage,specs,lane.control_rate) if resources is None else nullcontext(resources)
    with source as products, Usd.EditContext(stage,stage.GetSessionLayer()):
        resource = products[spec['primPath']]
        def observe():
            last, stamp, sampled = None, {}, {}
            for _ in range(8):
                rep.orchestrator.step(delta_time=0., pause_timeline=False, wait_for_render=True)
                stamp = dict(resource['reference'].get_data() or {})
                # At a fixed physical tick, ReferenceTime is constant even after a new real render.
                # Bypass the collection cache only for this off-record visual control.
                pixels = resource['tile'].read_rendered_pixels()
                sampled = dict(resource['read_time'].get_data() or {})
                after = dict(resource['reference'].get_data() or {})
                if (pixels is not None and stamp and stamp == after and
                        abs(sampled.get('simulationTime',-1.)-tick['simulationTime'])<=1e-7):
                    last = pixels[resource['tileIndex']]
            if last is None or lane._clock() != tick:
                raise RuntimeError(f'no coherent fixed-tick render: expected {tick}, reference {stamp}, sampled {sampled}')
            return last.astype(np.float32)
        base = observe()
        repeat = observe()
        try:
            cube = UsdGeom.Cube.Define(stage,path)
            cube.CreateSizeAttr(.24)
            cube.CreateDisplayColorAttr([Gf.Vec3f(1.,0.,1.)])
            cube.AddTranslateOp().Set(Gf.Vec3d(*position[:3]))
            cube.SetResetXformStack(True)
            foreign = observe()
            UsdGeom.PrimvarsAPI(cube).CreatePrimvar('omni:scenePartition',Sdf.ValueTypeNames.Token).Set('episode_'+str(index))
            local = observe()
        finally:
            stage.RemovePrim(path)
    delta = lambda a,b: float(np.mean(np.abs(a-b)))
    noise, hidden, visible = delta(base,repeat), delta(repeat,foreign), delta(foreign,local)
    return dict(camera=name,episode=index,unchangedSceneMeanError=noise,foreignWitnessMeanError=hidden,
                localWitnessMeanError=visible,physicsStep=tick['physicsStep'],
                discriminated=visible>max(2.,5*max(noise,hidden)) and hidden<=max(1.,3*noise))


def optical_control_only(stage, namespaces, env, view, ep, output):
    task = Task(**env['tasks'][0])
    world = World.restore(json.loads((view/'base/scene.json').read_bytes()))
    lanes = [RecordingLane(stage,path,i,env,view,task,output/('lane-'+str(i)),world)
             for i,path in enumerate(namespaces)]
    for lane in lanes:lane.prepare_cameras()
    from runtime.batched_camera import tiled_resources
    from isaacsim.core.simulation_manager import SimulationManager as manager
    specs = [spec for lane in lanes for spec in lane.camera_specs.values()]
    with tiled_resources(stage,specs,lanes[0].control_rate) as resources:
        from PIL import Image
        import omni.replicator.core as rep
        stamp = lanes[0]._clock()
        saved = {}
        deadline = time.monotonic()+90
        while len(saved)<len(resources) and time.monotonic()<deadline:
            rep.orchestrator.step(delta_time=0.,pause_timeline=False,wait_for_render=True)
            for i,lane in enumerate(lanes):
                for name,spec in lane.camera_specs.items():
                    key=str(i)+'/'+name
                    if key in saved:continue
                    res=resources[spec['primPath']]
                    a=dict(res['reference'].get_data() or {})
                    image=res['tile'].rgb(spec['primPath'],a)
                    t=dict(res['read_time'].get_data() or {})
                    if image is None or not a or a!=dict(res['reference'].get_data() or {}) or abs(t.get('simulationTime',-1)-stamp['simulationTime'])>1e-7:
                        continue
                    with Image.open(ep/'frames'/name/'000000.png') as baseline:
                        diff=image.astype(np.float32)-np.asarray(baseline.convert('RGB'),dtype=np.float32)
                    saved[key]={'meanAbsolute':float(np.abs(diff).mean()),'meanSigned':float(diff.mean())}
        if len(saved)!=len(resources) or lanes[0]._clock()!=stamp:
            raise RuntimeError('initial photometric reference is incomplete')
        initial = check_camera_partition(stage,lanes,resources=resources)
        # Exercise a terminal-like tick between camera deadlines. These four ticks are diagnostic only.
        for _ in range(lanes[0].substeps):manager.step(steps=1,update_fabric=False)
        controls = [check_camera_partition(stage,lanes,index=i,camera_name=name,resources=resources)
                    for i,lane in enumerate(lanes) for name in lane.camera_specs]
    return dict(scope='independent fixed-clock optical qualification only',lanes=len(lanes),
                partitionControl=initial,initialPhotometry=saved,betweenDeadlines=controls,
                allViewsDiscriminated=initial['discriminated'] and all(v['discriminated'] for v in controls))
