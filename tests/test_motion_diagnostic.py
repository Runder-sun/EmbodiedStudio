"""System diagnostic fixtures for physical clock and feedback boundaries."""
import unittest
from setup.motion_diagnostic import advance_ticks, policy_snapshot, sample_offsets


class MotionDiagnosticTests(unittest.TestCase):
    def test_persistent_drive_batches_native_ticks(self):
        events=[]
        advance_ticks(4, False, lambda n: events.append(n), lambda: events.append('write'))
        self.assertEqual(events,[4])

    def test_instantaneous_commands_are_resubmitted_before_each_later_tick(self):
        events=[]
        advance_ticks(3, True, lambda n: events.append(n), lambda: events.append('write'))
        self.assertEqual(events,[1,'write',1,'write',1])

    def test_policy_never_sees_private_contact_or_camera(self):
        io={'streams':{'q':{'visibleToPolicy':True}, 'contact':{'visibleToPolicy':False}}}
        raw={'streams':{'q':[1], 'contact':[8]},'streamStatus':{'q':{},'contact':{}},'cameraFrames':{'rgb':{}}}
        public=policy_snapshot(raw,io)
        self.assertEqual(public['streams'],{'q':[1]})
        self.assertEqual(public['streamStatus'],{'q':{}})
        self.assertEqual(public['cameraFrames'],{})

    def test_non_aligned_sensor_uses_last_due_tick_at_or_before_boundary(self):
        self.assertEqual(sample_offsets(10,20,{4,6,40}),[8])
        self.assertEqual(sample_offsets(20,30,{4,6,40}),[8])
        self.assertEqual(sample_offsets(30,40,{4,6,40}),[6])

    def test_diagnostic_cap_stops_rpc_even_when_controller_keeps_sending_actions(self):
        from types import SimpleNamespace
        from setup.motion_diagnostic import MotionTrace, MotionLimitReached
        trace = MotionTrace.__new__(MotionTrace)
        trace._failed = False
        trace.cycles = trace.limit = 2
        trace.env = SimpleNamespace(time=0.2, physical_seconds=30)
        with self.assertRaises(MotionLimitReached):
            trace.step({},0.1)

    def test_live_step_reapplies_only_transient_ports_with_frozen_single_argument_writer(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        import sys
        from setup.motion_diagnostic import MotionTrace
        ticks = [0]
        def step(*,steps,update_fabric):
            ticks[0] += steps
        calls = []
        def write(values):
            calls.append(values)
            return values
        env = SimpleNamespace(time=0.,physical_seconds=1.,active_targets={},substeps=3,physics_rate=30,
                              _clock=lambda:dict(physicsStep=ticks[0],stageId=2,time=ticks[0]/30),
                              _write_ports=write,_contact_cache={})
        trace = MotionTrace.__new__(MotionTrace)
        trace.env,trace._failed,trace.cycles,trace.limit=env,False,0,1
        trace.io={'clock':{},'ports':{'arm':{'persistence':'persistent'},'effort':{'persistence':'per_physics_step'}}}
        trace._physics_seconds=trace.step_seconds=0.
        trace.held_periods=set();trace.sample=Mock();trace.state={}
        action={'arm':[1.],'effort':[.5]}
        modules={'isaacsim.core.experimental.utils.backend':SimpleNamespace(use_backend=lambda *a,**kw:nullcontext()),
                 'isaacsim.core.simulation_manager':SimpleNamespace(SimulationManager=SimpleNamespace(step=step))}
        with patch.dict(sys.modules,modules),patch('runtime.robot.native_control_action',return_value=action),patch('runtime.robot.native_control_cycles',return_value=1):
            trace.step(action,.1)
        self.assertEqual(calls,[action,{'effort':[.5]},{'effort':[.5]}])
