"""SYSTEM_VERIFICATION_ONLY: CPU fixtures for installed-agent grading context and replay."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from runtime import consumption, records, worker
from tests.test_generated_rubrics import selected, task
from tests.test_records import BASE_IO, COMMAND, observation


ROOT = '/World/robot_61726d/model'
AGENT = ROOT + '/gripper'
OBJECT = '/World/object'
SUPPORT = '/World/support'


def fixture_io(paths):
    io = deepcopy(BASE_IO)
    io['streams']['contacts'] = {'source': {'reader': 'contact_report', 'path': '/World/physics',
        'actors': [OBJECT], 'field': 'headers'}, 'actorPaths': list(paths),
        'dtype': 'int64', 'shape': [None, 13], 'units': 'native_integer_fields',
        'frame': 'native_identity', 'origin': 'native_output', 'rateHz': 50,
        'visibleToPolicy': True, 'required': True}
    return io


def observed(time, other):
    value = observation(time)
    value['streams']['contacts'] = [[0]*9 + [0, other, 0, other]]
    return value


SOURCE = '''def evaluate(task, facts, state):
    context = facts['runtimeContext']
    paths = context['contactActorPaths']['contacts']
    agents = context['agentActorPaths']
    snapshot = facts['initialSnapshot']['truth'] if state is None else facts['truthAfter']
    rows = snapshot['streams']['contacts']
    touching = any(paths[row[10]] in agents for row in rows)
    released = bool(context['hasInstalledAgent'] and state and state['touching'] and not touching)
    return {'state': {'touching': touching, 'released': released}, 'result': {
        'success': released, 'terminated': released, 'reward': float(released),
        'details': {'released': released}}}
'''
LEGACY = '''def evaluate(task, facts, state):
    assert 'runtimeContext' not in facts
    done = facts['phase'] == 'transition'
    return {'state': {'done': done}, 'result': {'success': done, 'terminated': done,
        'reward': float(done), 'details': {}}}
'''


class RubricContextTests(unittest.TestCase):
    def test_pure_scene_preserves_contact_index_order(self):
        io = fixture_io([SUPPORT, OBJECT])
        io['ports'] = {}
        io['streams'] = {'contacts': io['streams']['contacts']}
        context = worker.build_rubric_context({'compiled': {'bindings': {'objectPaths': {'object': OBJECT}}}}, io)
        self.assertEqual(context, {'schema': 'sceneagent-rubric-context-v1',
            'contactActorPaths': {'contacts': [SUPPORT, OBJECT]}, 'agentRobots': [],
            'agentActorPaths': [], 'hasInstalledAgent': False})
        io['streams']['contacts']['actorPaths'].append(AGENT)
        self.assertEqual(context['contactActorPaths']['contacts'], [SUPPORT, OBJECT])
        io['ports'] = deepcopy(BASE_IO['ports'])
        self.assertTrue(worker.build_rubric_context({}, io)['hasInstalledAgent'])

    def test_base_robot_and_overlay_paths(self):
        manifest = {'compiled': {'bindings': {'objectPaths': {'arm': ROOT, 'object': OBJECT}}}}
        io = fixture_io([OBJECT, SUPPORT, AGENT, ROOT + '_other'])
        io['ports']['arm.drive'] = io['ports'].pop('arm')
        io['ports']['arm.drive']['source']['path'] = ROOT
        io['streams']['arm.joints'] = io['streams'].pop('q')
        io['streams']['arm.joints']['source']['path'] = ROOT
        base = worker.build_rubric_context(manifest, io)
        self.assertEqual([(r['id'], r['primPath']) for r in base['agentRobots']], [('arm', ROOT)])
        self.assertEqual(base['agentRobots'][0]['ports'], {'drive': 'arm.drive'})
        self.assertEqual(base['agentRobots'][0]['streams'], {'joints': 'arm.joints'})
        self.assertEqual(base['agentActorPaths'], [AGENT])
        self.assertTrue(base['hasInstalledAgent'])
        other = '/World/robot_6f74686572/model'
        overlay = deepcopy(manifest)
        overlay['compiled']['bindings']['objectPaths']['other'] = other
        overlay['compiled']['robots'] = [{'id': 'other', 'primPath': other,
            'ports': {}, 'streams': {}, 'frames': {'tool': {'bodyPath': other+'/link'}}}]
        overlay['_robotSetup'] = {'robotSetupRef': 'fixture', 'robotSetupSha256': 'a'*64}
        io['streams']['contacts']['actorPaths'].extend([other, other + '/link'])
        io['streams']['points'] = deepcopy(io['streams']['contacts'])
        context = worker.build_rubric_context(overlay, io)
        self.assertEqual(list(context['contactActorPaths']), ['contacts', 'points'])
        self.assertEqual(context['contactActorPaths']['contacts'], io['streams']['contacts']['actorPaths'])
        self.assertEqual(context['agentActorPaths'], sorted([AGENT, other, other + '/link']))
        self.assertEqual([r['id'] for r in context['agentRobots']], ['arm', 'other'])
        self.assertEqual(context['agentRobots'][1]['frames'], {'tool': {'bodyPath': other+'/link'}})
        self.assertEqual(base['agentActorPaths'], [AGENT])
        io['streams']['contacts']['actorPaths'] = [OBJECT, SUPPORT]
        io['streams'].pop('points')
        context = worker.build_rubric_context(overlay, io)
        self.assertEqual(context['agentActorPaths'], [])
        self.assertTrue(context['hasInstalledAgent'])

    def test_replay_and_legacy_consumption(self):
        io = fixture_io([OBJECT, SUPPORT, AGENT])
        manifest = {'compiled': {'bindings': {'objectPaths': {'arm': ROOT}}}}
        context = worker.build_rubric_context(manifest, io)
        command = [sys.executable, '-c', 'from runtime.worker import rubric_entry; rubric_entry()']
        for source, runtime_context in ((SOURCE, context), (LEGACY, None)):
            with self.subTest(context=runtime_context is not None), tempfile.TemporaryDirectory() as name, \
                 patch.object(worker, 'controller_command', return_value=command):
                directory = Path(name)
                recorder = records.Recorder(directory, io=io, rubric_context=runtime_context)
                session = worker.RubricSession(task(), selected(source), record_root=directory)
                try:
                    before, after = observed(0, 2), observed(.02, 1)
                    recorder.begin({'observation': before, 'truth': deepcopy(before)}, session)
                    recorder.commit(before, COMMAND, COMMAND, after, 10,
                        truth_before=deepcopy(before), truth_after=deepcopy(after))
                    self.assertTrue(session.last_result['success'])
                    saved_state = deepcopy(session.state)
                finally:
                    recorder.close('completed')
                    session.close()
                rows, index, tail = records.read_transitions(directory)
                self.assertFalse(tail)
                self.assertEqual(rows[0]['rubricState'], saved_state)
                self.assertNotIn('runtimeContext', rows[0]['facts'])
                self.assertNotIn('runtimeContext', index['initialRubric']['facts'])
                self.assertEqual(index.get('rubricContext'), runtime_context)
                self.assertEqual(rows[0]['factsDigest'], records._physical_digest(records.cycle_facts(rows[0], runtime_context)))
                report = worker.recompute_rubric(task(), selected(source), directory, io=io)
                self.assertEqual(report['result'], rows[0]['rubricResult'])
                self.assertEqual(report['scoreStatus'], 'available')
                self.assertEqual(records.load_batch(directory, io)['lastResult'], report['result'])
                consumption.validate_record_rubric_context(index)
                if runtime_context is not None:
                    changed = deepcopy(index)
                    changed['rubricContext']['agentRobots'][0]['frames'] = {'tool': {'bodyPath': AGENT}}
                    records.atomic_json(directory/'records.json', changed)
                    consumption.validate_record_rubric_context(changed)
                    with self.assertRaisesRegex(ValueError, 'reset rubric facts'):
                        records.read_transitions(directory)
                    changed = deepcopy(index)
                    changed['rubricContext']['contactActorPaths']['contacts'] = [SUPPORT, OBJECT, AGENT]
                    records.atomic_json(directory/'records.json', changed)
                    with self.assertRaisesRegex(ValueError, 'contact|I/O'):
                        consumption.validate_record_rubric_context(changed)
                    with self.assertRaises(ValueError):
                        records.load_batch(directory, io)

    def test_environment_passes_context_before_recorded_reset_only_for_capable_base(self):
        io = fixture_io([OBJECT, SUPPORT, AGENT])
        command = [sys.executable, '-c', 'from runtime.worker import rubric_entry; rubric_entry()']
        for enabled in (True, False):
            manifest = {'compiled': {'io': io, 'bindings': {'objectPaths': {'arm': ROOT}}},
                'capabilities': {'rubricRuntimeContext': enabled},
                '_robotSetup': {'robotSetupRef': 'fixture', 'robotSetupSha256': 'a'*64}}
            with self.subTest(enabled=enabled), tempfile.TemporaryDirectory() as name, \
                 patch.object(worker, 'controller_command', return_value=command):
                output = Path(name)
                source = SOURCE if enabled else LEGACY
                with closing(worker.RubricSession(task(), selected(source), record_root=output)) as session:
                    def environment(compiled, world, directory, *args, rubric_session=None, **kwargs):
                        recorder = records.Recorder(directory, io=compiled['io'])
                        before = observed(0, 2)
                        recorder.begin({'observation': before, 'truth': deepcopy(before)}, rubric_session)
                        return SimpleNamespace(recorder=recorder)
                    with patch.dict(sys.modules, {'runtime.simulation': SimpleNamespace(Environment=environment)}):
                        env = worker.load_environment(output, manifest, None, output, task(), rubric_session=session)
                    try:
                        self.assertEqual(env.recorder.index['initialRubric']['scoreStatus'], 'available')
                        self.assertEqual('rubricContext' in env.recorder.index, enabled)
                    finally:
                        env.recorder.close('completed')

    def test_context_validation_rejects_invalid_metadata(self):
        context = worker.build_rubric_context({'compiled': {'bindings': {'objectPaths': {'arm': ROOT}}}},
            fixture_io([OBJECT, AGENT]))
        worker.validate_rubric_context(context)
        for mutation in (lambda c: c.update(schema='unknown'),
                         lambda c: c['agentActorPaths'].append(AGENT),
                         lambda c: c['contactActorPaths']['contacts'].append(OBJECT),
                         lambda c: c['agentRobots'][0].update(frames={'bad': float('nan')}),
                         lambda c: c.update(hasInstalledAgent=1)):
            changed = deepcopy(context)
            mutation(changed)
            with self.assertRaises(ValueError):
                worker.validate_rubric_context(changed)


if __name__ == '__main__':
    unittest.main()
