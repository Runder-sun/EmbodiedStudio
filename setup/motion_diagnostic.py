"""Live unscored physical diagnostic; never creates or publishes a demonstration."""
from collections import ChainMap
from copy import deepcopy
import math
import json
import os
from pathlib import Path
import sys
import time
import traceback


def advance_ticks(count, instantaneous, step, reapply):
    if not instantaneous:
        step(count)
        return
    step(1)
    for _ in range(1, count):
        reapply()
        step(1)


def sample_offsets(start, end, periods):
    # Native sensors may sample between control boundaries. Keep their last due sample.
    return sorted({end-end%period-start for period in periods if start < end-end%period < end})


def policy_snapshot(snapshot, io):
    visible = {name for name, spec in io['streams'].items() if spec['visibleToPolicy']}
    return {**snapshot, 'cameraFrames': {},
            'streams': {k:v for k,v in snapshot['streams'].items() if k in visible},
            'streamStatus': {k:v for k,v in snapshot['streamStatus'].items() if k in visible}}


class MotionLimitReached(BaseException):
    """Stop the isolated RPC loop at the already committed diagnostic boundary."""


class MotionTrace:
    """Use the frozen actuator bindings and PhysX clock. Commit a numeric trace at control boundaries."""
    record = True
    last_result = None

    def __init__(self, env, output, trace, resources, cycle_limit):
        from runtime.records import atomic_json
        self.env = env
        self.source_directory, self.resource_refs, self.world = env.source_directory, resources, env.world
        self.io = deepcopy(env.io)
        self.io['streams'] = {name: spec for name,spec in env.io['streams'].items()
                              if spec['source']['reader'].startswith(('joint_', 'root_', 'rigid_'))
                              or spec['source']['reader'] == 'contact_report'}
        env.io = self.io
        self.held_periods = {env.physics_rate//spec['rateHz'] for spec in self.io['streams'].values()
                             if spec['visibleToPolicy'] and env.substeps % (env.physics_rate//spec['rateHz'])}

        self.trace = trace
        self.sensor_directory = output/'policy-sensors'
        self.sensor_directory.mkdir()
        self.cycles = 0
        self.limit = cycle_limit
        self._failed = False
        self._array_cache = {}
        self.step_seconds = 0.
        self._sample_seconds = 0.
        self._physics_seconds = 0.
        self.committed_step = 0
        atomic_json(output/'io.json',self.io)
        self.sample({})

    def sample(self, applied):
        from runtime.records import validate_streams
        t = time.monotonic()
        snapshot = self.env.export_state()
        public = (self.env._observe_raw(truth=False) if self.held_periods else policy_snapshot(snapshot,self.io))
        # Read-only sensor files are published only for streams visible to the controller.
        cache = ChainMap({}, self._array_cache)
        state = validate_streams(public,self.io,directory=self.sensor_directory,write=True,_array_cache=cache)
        self._array_cache = cache.maps[0]
        self.trace.write(json.dumps({**snapshot, 'cycle':self.cycles,'appliedAction':applied,
            'streams':{k:v.tolist() for k,v in snapshot['streams'].items()}},allow_nan=False,separators=(',',':'))+'\n')
        self.trace.flush()
        self.state = state
        self.committed_step = snapshot['physicsStep']
        self._sample_seconds += time.monotonic()-t

    @property
    def truncated(self):
        return self.cycles >= self.limit or self.env.time >= self.env.physical_seconds-1e-9

    def observe(self, task=None, truth=False):
        if self._failed:
            raise RuntimeError('motion diagnostic lost its physical boundary')
        return self.state

    def reset(self, seed):
        if self.cycles or seed != self.world.seed:
            raise ValueError('motion diagnostic reset requires the original initial condition')
        return self.observe()

    def step(self, action, seconds):
        if self._failed:
            raise ValueError('motion diagnostic has failed')
        if self.truncated:
            raise MotionLimitReached()
        from isaacsim.core.experimental.utils.backend import use_backend
        from isaacsim.core.simulation_manager import SimulationManager as Sim
        from runtime.robot import native_control_action, native_control_cycles
        t = time.monotonic()
        env = self.env
        cycles = native_control_cycles(seconds,self.io['clock'],env.time,env.physical_seconds)
        commands = native_control_action(action,self.io,env.active_targets)
        instantaneous = {k:v for k,v in commands.items() if self.io['ports'][k]['persistence'] != 'persistent'}
        def simulate(ticks):
            started = time.monotonic()
            try:
                Sim.step(steps=ticks,update_fabric=False)
            finally:
                self._physics_seconds += time.monotonic()-started

        with use_backend('tensor',raise_on_unsupported=True,raise_on_fallback=True):
            try:
                for _ in range(min(cycles,self.limit-self.cycles)):
                    before = env._clock()
                    applied = env._write_ports(commands)
                    start = before['physicsStep']
                    sampled = 0
                    offsets = sample_offsets(start,start+env.substeps,self.held_periods)
                    for offset in [*offsets,env.substeps]:
                        if instantaneous and sampled:
                            env._write_ports(instantaneous)
                        advance_ticks(offset-sampled,instantaneous,simulate,
                                      lambda: env._write_ports(instantaneous))
                        if offset != env.substeps:
                            if env._clock()['physicsStep'] != start+offset:
                                raise RuntimeError('native sensor tick differs from the requested sampling boundary')
                            env._observe_raw(truth=False)
                        sampled = offset
                    after = env._clock()
                    if (after['stageId'] != before['stageId'] or after['physicsStep']-before['physicsStep'] != env.substeps
                            or abs(after['time']-before['time']-env.substeps/env.physics_rate)>1e-7):
                        raise RuntimeError('unexpected physical clock change')
                    env.steps = after['physicsStep']
                    env._contact_cache.clear()
                    self.cycles += 1
                    self.sample(applied)
            except BaseException:
                self._failed = True
                raise
            finally:
                self.step_seconds += time.monotonic()-t
        return self.state


def native(request, output):
    from runtime import simulation, worker
    from runtime.records import atomic_json
    from runtime.scene import Task, World
    from runtime.robot import native_clock
    started = time.monotonic()
    build = request['build']
    task = Task(**request['task'])
    world = World.restore(request['world'])
    selected = request['selected']
    _, rate, _ = native_clock(build['io']['clock'])
    limit = min(request.get('cycles') or sys.maxsize, math.floor(task.execution['physicalSeconds']*rate+1e-8))
    receipt = dict(request['identity'], kind='live_motion_diagnostic', status='initializing',
        demonstrationEligible=False, score=None, cameraFrames=0, physicsRateHz=build['io']['clock']['physicsRateHz'],
        controlRateHz=rate, sampling='reset and completed control boundaries; substep-only contacts can be missed',
        cycleLimit=limit, diagnosticRef=request['diagnosticRef'])
    atomic_json(output/'receipt.json',receipt)
    env = motion = None
    try:
        # The USD and solver settings stay frozen. No RTX sensor or rubric is created.
        compiled = dict(build['compiled'],recordingCameras={})
        task.recording = {'primaryCameraId':None,'cameras':[]}
        task.measurements = {**task.measurements,'camera':{'cameraIds':[],'visibleToPolicy':False}}
        env = simulation.Environment(compiled,world,output/'native',worker.progress,task=task,record=False,
                                     source_directory=Path(request['sourceDirectory']))
        # Diagnostic readers below use physics tensors and the native contact report.
        # Static path bindings stay in USD, while PhysX owns all dynamic state.
        import carb
        from omni.physx.bindings import _physx
        settings = carb.settings.get_settings()
        for flag in (_physx.SETTING_UPDATE_TO_USD,_physx.SETTING_UPDATE_VELOCITIES_TO_USD,
                     _physx.SETTING_UPDATE_PARTICLES_TO_USD):
            settings.set_bool(flag, False)
            if settings.get_as_bool(flag):
                raise RuntimeError('could not disable diagnostic USD writeback')
        with (output/'trace.jsonl').open('x') as trace:
            motion = MotionTrace(env,output,trace,build.get('resources',{}),limit)
            receipt.update(status='running',startupSeconds=time.monotonic()-started)
            atomic_json(output/'receipt.json',receipt)
            ctrl_start = time.monotonic()
            try:
                control = worker.run_controller(motion,task,selected['sourceFiles'][selected['sourceRef']],
                    source_files=selected['sourceFiles'],source_ref=selected['sourceRef'],max_seconds=request['controllerSeconds'])
                receipt.update(status='cycle_limit' if motion.truncated else 'controller_returned',
                               controllerCalls=control['actionCalls'],controllerDiagnostics=control['exitDiagnostics'])
            except MotionLimitReached:
                receipt.update(status='cycle_limit')
            receipt['controllerWallSeconds'] = time.monotonic()-ctrl_start
    except BaseException as error:
        receipt.update(status='failed',error=type(error).__name__+': '+str(error))
        traceback.print_exc()
    finally:
        if motion is not None:
            receipt.update(completedCycles=motion.committed_step//env.substeps,committedPhysicalSteps=motion.committed_step,
                           simulationSeconds=env.time,stepSeconds=motion.step_seconds,
                           physicsCallSeconds=motion._physics_seconds,sampleSeconds=motion._sample_seconds)
        if env is not None:
            try:
                clock = env._clock()
                receipt.update(physicalSteps=clock['physicsStep'],simulationSeconds=clock['time'])
            except Exception as error:
                receipt.update(physicalSteps=None,simulationSeconds=None,clockError=str(error),status='failed')
        try:
            if env is not None:
                env.close()
        except Exception as error:
            receipt.update(status='failed',closeError=str(error))
        receipt['workerSecondsThroughClose'] = time.monotonic()-started
        atomic_json(output/'receipt.json',receipt)
    return receipt['status'] != 'failed'


if __name__ == '__main__':
    request = json.load(sys.stdin)
    import ctypes
    import signal
    if ctypes.CDLL(None,use_errno=True).prctl(1,signal.SIGTERM,0,0,0) or os.getppid()!=request['parentPid']:
        raise RuntimeError('motion diagnostic supervisor is unavailable')
    sys.path.insert(0,request['snapshot'])
    from runtime import simulation
    code = 1
    try:
        code = 0 if native(request,Path(request['output'])) else 1
    finally:
        simulation.shutdown(code)
    sys.exit(code)
