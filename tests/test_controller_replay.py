"""Diagnostic replay must stop before returning observations for different actions."""
from io import BytesIO
import json
import unittest

from setup.replay_controller import Prefix, EndOfPrefix
from tests.test_native_records import IO, COMMAND


class ReplayTests(unittest.TestCase):
    def env(self):
        obs = {'time': 0, 'streams': {}, 'cameraFrames': {}}
        score = {'success': False, 'terminated': False, 'reward': 0}
        initial = {'io': IO, 'initialSnapshot': {'observation': obs}, 'initialRubric': {'result': score},
                   'committedCycles': 2}
        lines = [json.dumps(dict(cycleId=i, targetAction=COMMAND, nextObservation=dict(obs, time=(i+1)/50),
                                 rubricResult=dict(score, terminated=i==1), truncated=False)) for i in range(2)]
        return Prefix(initial, BytesIO(('\n'.join(lines)+'\n').encode()), .04, 0, lambda obs: None, {'arm':[0,0,0]})

    def test_mismatch_never_releases_future_observation(self):
        env=self.env()
        env.step(COMMAND,.02)
        with self.assertRaises(EndOfPrefix):
            env.step({'arm':[.1,.2,.2]},.02)
        self.assertEqual(env.observe()['time'],.02)
        self.assertEqual(env.matched,1)
        self.assertEqual(env.changed_ports,['arm'])

    def test_multicycle_returns_historical_termination(self):
        env=self.env()
        self.assertEqual(env.step(COMMAND,.04)['time'],.04)
        self.assertTrue(env.last_result['terminated'])
        self.assertEqual(env.matched,2)

    def test_first_difference_identifies_the_pre_action_boundary_and_changed_values(self):
        env=self.env()
        env.step(COMMAND,.02)
        with self.assertRaises(EndOfPrefix):env.step({'arm':[.1,.2,.2]},.02)
        d=env.first_difference
        self.assertEqual((d['cycleId'],d['matchedSimulationSeconds']),(1,.02))
        self.assertEqual((d['port'],d['component'],d['recorded'],d['proposed']),('arm',2,COMMAND['arm'][2],.2))
