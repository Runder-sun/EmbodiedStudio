"""Read-only controller diagnostic against a previously published native episode."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace


class EndOfPrefix(BaseException):
    """Unwind the frozen RPC loop immediately, including controllers that retry errors."""


class Prefix:
    def __init__(self, index, rows, duration, seed, expose, initial_targets):
        self.io = index['io']
        self.state = index['initialSnapshot']['observation']
        self.last_result = index['initialRubric']['result']
        self.total = index['committedCycles']
        self.truncated = index['initialRubric'].get('scoreStatus') == 'unavailable'
        self.rows, self.duration, self.expose = rows, duration, expose
        self.world = SimpleNamespace(seed=seed)
        self.active_targets = dict(initial_targets)
        self.changed_ports = []
        self.first_difference = None
        self.matched = 0
        self.expose(self.state)

    def reset(self, seed):
        if self.matched or seed != self.world.seed:
            raise ValueError('reset differs from the recorded initial condition')
        return self.state

    def observe(self, task=None, truth=False):
        return self.state

    def step(self, commands, seconds):
        from runtime.robot import native_control_action, native_control_cycles
        from runtime.records import _typed_array
        if self.last_result['terminated'] or self.truncated:
            raise ValueError('ended native episode requires a fresh process')
        cycles = native_control_cycles(seconds, self.io['clock'], self.state['time'], self.duration)
        commands = native_control_action(commands, self.io, self.active_targets)
        target = {key: _typed_array(value, self.io['ports'][key]).tolist() for key,value in commands.items()}
        for _ in range(cycles):
            if self.matched == self.total:
                raise EndOfPrefix('record_exhausted')
            row = json.loads(next(self.rows))
            if row['cycleId'] != self.matched:
                raise ValueError('committed cycle identity mismatch')
            historical = row['targetAction']
            if historical != target:
                self.changed_ports = sorted(k for k in historical.keys() | target.keys() if historical.get(k) != target.get(k))
                port = self.changed_ports[0]
                left, right = historical.get(port), target.get(port)
                at = next((i for i,(a,b) in enumerate(zip(left or [], right or [])) if a!=b), 0)
                self.first_difference = {'cycleId':self.matched, 'matchedSimulationSeconds':self.state['time'],
                    'port':port, 'component':at, 'recorded':left[at] if left is not None else None,
                    'proposed':right[at] if right is not None else None}
                raise EndOfPrefix('action_changed')
            self.active_targets.update({k:v for k,v in target.items() if self.io['ports'][k]['persistence']=='persistent'})
            self.state = row['nextObservation']
            self.last_result = row['rubricResult']
            self.truncated = row['truncated']
            self.matched += 1
            # An actual multi-cycle request makes intermediate sensor files visible too.
            self.expose(self.state)
            if self.last_result['terminated'] or self.truncated:
                break
        return self.state


@contextmanager
def diagnostic_device(root, request, peak):
    # Use the host admission implementation even when the frozen controller predates multi-GPU admission.
    if request.get('deviceCandidates'):
        if 'ADMISSION_SOURCE' in globals():
            import types
            policy = types.ModuleType('sceneagent_replay_admission')
            sys.modules[policy.__name__] = policy
            exec(compile(ADMISSION_SOURCE,'gpu_reservation.py','exec'),policy.__dict__)
        else:
            from runtime import gpu_reservation as policy
        with policy.reserve_available(root,request['deviceCandidates'],peak) as selection:
            yield selection
    else:
        from runtime.gpu_reservation import reserve_gpu
        device = request['device']
        with reserve_gpu(root,device,peak) as lease:
            yield device,lease


def launch_motion(root, snapshot, directory, build, world, task, selected, manifest, request, started):
    from dataclasses import asdict
    import signal
    import subprocess
    from runtime import worker
    from runtime.gpu_reservation import configured_peak, process_lease
    from runtime.records import atomic_json
    from runtime.jobs import _token, assign_device, worker_timeout

    cycles = request.get('cycles')
    if cycles is not None and (type(cycles) is not int or cycles < 1):
        raise ValueError('cycles must be a positive integer')
    device = request['device']
    previous = json.loads((root/'jobs'/manifest['publicationJobId']/'worker-request.json').read_bytes()) if manifest else {}
    peak = request.get('peakMiB') or configured_peak(root,previous)
    base = root/'diagnostics/motion-trials'
    base.mkdir(parents=True,exist_ok=True)
    if base.resolve() != base:
        raise ValueError('motion diagnostics must stay in the configured data directory')
    trial_id = request['trialId']
    if not re.fullmatch(r'trial-[a-zA-Z0-9_-]{1,80}',trial_id):
        raise ValueError('invalid motion diagnostic id')
    output = base/trial_id
    output.mkdir(mode=0o700)
    ref = str(output.relative_to(root))
    script = output/'motion_diagnostic.py'
    script.write_bytes(MOTION_SOURCE if '__file__' not in globals() else Path(__file__).with_name('motion_diagnostic.py').read_bytes())
    identity = {'projectId':build['projectId'],'sourceEpisode':manifest.get('episodeId'),'revision':build['revision'],
                'taskId':task.id,'robotSetupRef':manifest.get('robotSetupRef',request.get('robotSetupRef')),'seed':world.seed,'runtimeSnapshotRef':str(snapshot.relative_to(root)),
                'diagnosticCodeSha256':worker.digest(script),'behaviorDigest':selected['sourceDigest'],
                'helperDigests':selected['helperDigests'],'device':None if request.get('deviceCandidates') else device,
                'supervisor':{'pid':os.getpid(),'start':_token(os.getpid())}}
    data = {'identity':identity,'snapshot':str(snapshot),'output':str(output),'diagnosticRef':ref,
            'build':build,'sourceDirectory':str(directory),'world':world.snapshot(),'task':asdict(task),
            'selected':selected,'controllerSeconds':(manifest.get('limits') or worker.episode_budgets({},task))['controllerSeconds'],'cycles':cycles,
            'parentPid':os.getpid()}
    summary = {**identity,'kind':'live_motion_diagnostic','status':'queued','diagnosticRef':ref,
               'score':None,'demonstrationEligible':False}
    path = output/'receipt.json'
    atomic_json(path,summary)
    atomic_json(output/'behavior.json',selected)
    admission_started = time.monotonic()
    queue_seconds = None
    try:
        with diagnostic_device(root,request,peak) as (device,lease):
            identity['device'] = summary['device'] = device
            atomic_json(path,summary)
            queue_seconds = time.monotonic()-admission_started
            environment = dict(os.environ, OMNI_KIT_ACCEPT_EULA='YES', PYTHONUNBUFFERED='1', PYTHONDONTWRITEBYTECODE='1')
            assign_device(device,environment)
            for key, folder in [('TMPDIR','tmp'),('XDG_CACHE_HOME','cache'),('XDG_CONFIG_HOME','config'),
                                ('XDG_DATA_HOME','data'),('CUDA_CACHE_PATH','cuda-cache')]:
                destination = output/folder
                destination.mkdir()
                environment[key] = str(destination)
            for key, folder in [('WARP_CACHE_PATH','warp'),('TORCH_EXTENSIONS_DIR','torch-extensions')]:
                destination = root/'cache/isaac-6-trajectory-v5'/folder
                destination.mkdir(parents=True,exist_ok=True)
                environment[key] = str(destination)
            command = [sys.executable, str(script), '--portable', '--portable-root',str(output/'kit')]
            with (output/'run.log').open('wb') as log:
                try:
                    child = subprocess.Popen(command,stdin=subprocess.PIPE,stdout=log,stderr=subprocess.STDOUT,cwd=output,
                                             start_new_session=True, **lease.child_options(environment))
                except OSError as exc:
                    lease.finished = True
                    summary.update(status='failed',error=str(exc))
                    atomic_json(path,summary)
                    raise
                try:
                    child.communicate(json.dumps(data).encode(),timeout=worker_timeout(previous))
                except BaseException as exc:
                    if child.poll() is None:
                        os.killpg(child.pid,signal.SIGKILL)
                    child.wait()
                    summary = json.loads(path.read_bytes())
                    summary.update(status='interrupted',error=type(exc).__name__+': '+str(exc))
                    atomic_json(path,summary)
                    if not isinstance(exc,subprocess.TimeoutExpired):
                        raise
                finally:
                    if child.poll() is not None:
                        lease.finished = not any(process_lease(p.name)==lease.id for p in Path('/proc').iterdir() if p.name.isdecimal())
            summary = json.loads(path.read_bytes())
            if summary.get('status') != 'interrupted' and (child.returncode or summary.get('status') not in ('controller_returned','cycle_limit')):
                summary.update(status='failed',exitCode=child.returncode)
    except BaseException as error:
        summary = json.loads(path.read_bytes())
        if summary.get('status') not in ('interrupted','failed'):
            summary.update(status='interrupted' if isinstance(error,(KeyboardInterrupt,SystemExit)) else 'failed',
                           error=type(error).__name__+': '+str(error))
        atomic_json(path,summary)
        if isinstance(error,(KeyboardInterrupt,SystemExit)):
            raise
    summary['queueSeconds'] = queue_seconds
    summary['wallSeconds'] = time.monotonic()-started
    atomic_json(path,summary)
    return summary


def latest_replay_episode(project, revision, task, setup):
    """Only consider published expert episodes for this exact environment selection."""
    latest = None
    for path in (project/'episodes').glob('*/manifest.json'):
        if path.is_symlink() or path.parent.resolve() != path.parent:
            continue
        value = json.loads(path.read_bytes())
        if (value.get('projectId') != project.name or value.get('revision') != revision
                or value.get('taskId') != task or value.get('robotSetupRef') != setup
                or value.get('purpose') != 'demonstration' or value.get('controllerKind') != 'expert'
                or not value.get('publicationJobId') or not value.get('controlCycles')):
            continue
        job_id = value['publicationJobId']
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', job_id):
            raise ValueError('invalid episode publication job')
        status = json.loads((project.parent.parent/'jobs'/job_id/'status.json').read_bytes())
        if status['state'] == 'completed':
            candidate = (status['finishedAt'], path.stat().st_mtime_ns, path.parent.name)
            if latest is None or candidate > latest:latest = candidate
    if latest is None:
        raise ValueError('no published expert episode for this revision, task and robot setup')
    return latest[2]


def main(request):
    started = time.monotonic()
    root = Path(request['root']).resolve()
    project_id, episode_id = request['projectId'], request.get('episodeId')
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',project_id):
        raise ValueError('invalid project id')
    project = root/'projects'/project_id
    manifest = {}
    if not episode_id and request.get('mode') == 'replay':
        episode_id = latest_replay_episode(project,request.get('revision'),request.get('taskId'),request.get('robotSetupRef'))
    if episode_id:
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',episode_id) or (request.get('episodeId') and request.get('revision')):
            raise ValueError('select one episode or one frozen revision')
        episode = project/'episodes'/episode_id
        manifest = json.loads((episode/'manifest.json').read_bytes())
        revision = manifest['revision']
    else:
        if request.get('mode') != 'motion' or not request.get('taskId'):
            raise ValueError('motion diagnosis from a build requires a frozen revision and a task')
        revision = request.get('revision','')
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', revision):
        raise ValueError('invalid frozen revision')
    build = json.loads((project/'revisions'/revision/'manifest.json').read_bytes())
    snapshot_ref = build['runtimeSnapshotRef']
    if not re.fullmatch(r'runtime/[a-f0-9]{64}', snapshot_ref):
        raise ValueError('invalid frozen runtime reference')
    snapshot = root/snapshot_ref
    if snapshot.resolve() != snapshot or (snapshot/'runtime').resolve() != snapshot/'runtime':
        raise ValueError('redirected frozen runtime')
    checksum = hashlib.sha256()
    for path in sorted((snapshot/'runtime').iterdir()):
        if path.suffix == '.py' or path.name == 'motion-dependencies.json':
            if path.is_symlink() or not path.is_file():
                raise ValueError('invalid frozen runtime file')
            checksum.update(path.name.encode())
            checksum.update(path.read_bytes())
    if checksum.hexdigest() != snapshot.name or sys.executable != build['runtimeExecution']['python']:
        raise ValueError('frozen interpreter or source differs')
    sys.path.insert(0, str(snapshot))
    from runtime import worker
    from runtime.records import array_references, validate_publication
    from runtime.scene import Task
    from runtime.gpu_reservation import LEASE_ENV, configured_peak
    if manifest:
        validate_publication(manifest, root)
    if manifest and (manifest['episodeId'] != episode_id or manifest['projectId'] != project_id
            or manifest['artifacts']['manifest'] != str((episode/'manifest.json').relative_to(root))):
        raise ValueError('episode identity mismatch')
    payload = {'projectId':project_id, 'revision':revision}
    project,directory,build,world = worker.frozen(root,payload)
    setup_ref = manifest.get('robotSetupRef') if manifest else request.get('robotSetupRef')
    if setup_ref:
        directory,build,world,_ = worker.robot_environment(root,project,directory,build,world,
            {**payload,'robotSetupRef':setup_ref})
    task_id = manifest.get('taskId',request.get('taskId'))
    task = next((Task(**t) for t in build['tasks'] if t['id']==task_id),None)
    if task is None:
        raise ValueError('selected task is absent from the frozen build')
    files = worker.frozen_sources(directory,build)
    if 'behavior' in request:
        _, selected, _ = worker._select_controller(task, files, build, {'behavior':request['behavior']})
    elif manifest.get('behaviorRef'):
        selected,_ = worker.recorded_behavior(root,project,manifest)
    else:
        if manifest and manifest['controllerKind'] != 'expert':
            raise ValueError('provide an expert source for this replay')
        selected = worker.expert_sources(task,files,build['sourceDigests'])
    if request.get('mode') == 'motion':
        return launch_motion(root,snapshot,directory,build,world,task,selected,manifest,request,started)
    for key, filename in [('records','records.json'),('transitions','transitions.jsonl')]:
        if worker.digest(episode/filename) != manifest['artifactDigests'][key]:
            raise ValueError('published recording changed: '+filename)
    index = json.loads((episode/'records.json').read_bytes())
    original = json.loads((root/'jobs'/manifest['publicationJobId']/'worker-request.json').read_bytes())
    peak = request.get('peakMiB') or configured_peak(root,original)
    scratch = root/'tmp'
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix='controller-replay-') as temporary:
        sensors = Path(temporary)
        def expose(observation):
            items = []
            for ref in array_references(observation['streams']):
                if ref['ref'].startswith('arrays/block-'):
                    from runtime.records import expose_array, read_array
                    expose_array(episode, sensors, ref)
                    read_array(sensors, ref)
                else:
                    items.append((ref['ref'],ref['sha256']))
            items += [(frame['path'],frame['sha256']) for frame in observation.get('cameraFrames',{}).values() if 'path' in frame]
            for name, expected in items:
                src = worker.within(episode,name)
                dst = worker.within(sensors,name)
                if not dst.exists():
                    dst.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(src,dst)
                    if worker.digest(dst) != expected:
                        raise ValueError('recorded sensor digest differs: '+name)
        with (episode/'transitions.jsonl').open('rb') as rows:
            env = Prefix(index,rows,task.execution['physicalSeconds'],world.seed,expose,manifest['nativeInitialTargets'])
            env.source_directory,env.resource_refs,env.sensor_directory = directory,build.get('resources',{}),sensors
            with diagnostic_device(root,request,peak) as (device,lease):
                # Only the sandboxed numerical controller may need CUDA. No Kit process is started.
                os.environ.update(CUDA_VISIBLE_DEVICES=device['uuid'], CUDA_DEVICE_ORDER='PCI_BUS_ID',
                                  SCENEAGENT_GPU=str(device['index']))
                os.environ[LEASE_ENV] = lease.id
                try:
                    worker.run_controller(env,task,selected['sourceFiles'][selected['sourceRef']],
                        source_files=selected['sourceFiles'], source_ref=selected['sourceRef'],
                        max_seconds=manifest['limits']['controllerSeconds'])
                    status = 'controller_returned'
                    detail = None
                except EndOfPrefix as stop:
                    status,detail = str(stop),None
                except worker.ControllerExecutionError as error:
                    status,detail = 'controller_error',str(error)[-2000:]
                finally:
                    os.environ.pop(LEASE_ENV,None)
    return {'kind':'recorded_controller_replay','episodeId':episode_id,'revision':revision,
            'behaviorDigest':selected['sourceDigest'],'helperDigests':selected['helperDigests'],
            'device':device,'taskId':task.id,'robotSetupRef':setup_ref,'recordedBehaviorDigest':manifest.get('controllerDigest'),
            'recordedExecutionStatus':manifest.get('executionStatus'),'firstDifference':env.first_difference,
            'status':status,'error':detail,'changedPorts':env.changed_ports,'matchedCycles':env.matched,'recordedCycles':env.total,
            'matchedSimulationSeconds':env.state['time'],'wallSeconds':time.monotonic()-started,
            'newPhysicsSteps':0,'demonstrationEligible':False}


if __name__ == '__main__':
    request = json.load(sys.stdin)
    if request.get('mode') == 'motion':
        import signal
        def interrupted(signum, frame):
            raise KeyboardInterrupt('motion diagnostic connection stopped: '+str(signum))
        signal.signal(signal.SIGTERM,interrupted)
        signal.signal(signal.SIGHUP,interrupted)
    print(json.dumps(main(request),allow_nan=False))
