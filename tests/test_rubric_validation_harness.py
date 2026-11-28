"""SYSTEM_VERIFICATION_ONLY: synthetic tests of the common blind/replay harness."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]/'examples'/'rubric_validation'
sys.path.insert(0, str(HERE))
from metrics import metrics, comparison_markdown, paired_metrics
from blind_bundle import build_bundle, verify_bundle
from replay_evaluator import replay, prepare_cases


def row(task, index, truth, prediction, status='scored'):
    return dict(taskId=task, caseId=str(index), truth=truth, prediction=prediction, status=status)


class MetricsTests(unittest.TestCase):
    def test_paper_numbers(self):
        rows = [row(f'T{i % 20 + 1:02}', i, t, p) for i, (t, p) in enumerate(
            [(True, True)]*26 + [(False, False)]*79 + [(True, False)]*14 + [(False, None)])]
        result = metrics(rows)
        self.assertEqual([result[k] for k in ('N','valid','tp','tn','fp','fn','unknown','error')],
                         [120,119,26,79,0,14,1,0])
        for key, expected in {'balancedAccuracy':'82.50%', 'accuracy':'88.24%', 'fpr':'0.00%',
                              'fnr':'35.00%', 'correctOverN':'87.50%'}.items():
            self.assertEqual(f'{result[key]:.2%}', expected)
        self.assertEqual(result['taskBootstrap95CI'], metrics(rows)['taskBootstrap95CI'])
        self.assertEqual(result['taskBootstrap95CI']['accuracy']['definedReplicates'],10000)

    def test_task_equal_layout_and_missing_values(self):
        rows = [row('A',0,True,True),row('A',1,False,False),
                row('B',0,True,None),row('B',1,True,None,'scoring_error'),
                row('B',2,False,False),row('B',3,False,False)]
        result = metrics(rows, confidence=False)
        self.assertEqual(result['LBC'],.75)
        self.assertEqual(result['balancedAccuracy'],1.)
        self.assertEqual(result['correctOverN'],4/6)
        self.assertEqual(result['unknown'],1)
        self.assertEqual(result['error'],1)
        self.assertIsNone(metrics(rows[:1],confidence=False)['LBC'])
        after = deepcopy(rows)
        after[2]['prediction'] = True
        after[3].update(prediction=True,status='scored')
        delta = paired_metrics(rows,after)
        self.assertEqual(delta['LBC']['definedReplicates'],10000)
        self.assertEqual(delta['LBC']['interval'],[0.,.5])
        with self.assertRaises(ValueError):
            paired_metrics(rows,after[:-1])
        table = comparison_markdown({'未见盲测':{'before':result,'after':metrics(after,confidence=False)}})
        self.assertIn('未见盲测·修改前',table)
        self.assertIn('同集诊断·修改后',table)
        self.assertIn('真实多本体数采·修改后',table)
        self.assertIn('75.00%',table)


def write(path, value):
    path.write_text(json.dumps(value))


class BlindTests(unittest.TestCase):
    def test_allowlist_and_verifiable_proof(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            reference = root/'reference.json'
            metadata, geometry = root/'metadata', root/'geometry'
            (metadata/'T01').mkdir(parents=True)
            geometry.mkdir()
            write(reference,[{'id':'T01','originalTaskText':'Move cube into bowl.',
                              'oldScores':[0,1], 'requirements':[{'truth':True}]}])
            io = {'schema':'sceneagent-native-io-v1','clock':{'physicsRateHz':20,'controlRateHz':20},
                  'ports':{},'streams':{}}
            manifest = {'revision':'fixture','io':io,
                        'tasks':[{'bindings':{'cube':{'objectId':'cube'}},'evaluation':{'cases':[{'expected':False}]}}],
                        'compiled':{'io':io,'bindings':{'objectPaths':{'cube':'/World/cube'}}},
                        'scores':{'old':0.4}}
            geo = {'taskId':'T01','revision':'fixture','objects':{'cube':{
                'path':'/World/cube','initialPose':[0,0,1,1,0,0,0],
                'localMin':[-.1]*3,'localMax':[.1]*3,'truth':False,
                'testFragment':'do not copy'}}}
            write(metadata/'T01'/'manifest.json',manifest)
            write(geometry/'T01.json',geo)
            out = build_bundle('T01',root/'blind',reference=reference,metadata=metadata,geometry=geometry)
            self.assertTrue(verify_bundle(out)['blindLeakCheckPassed'])
            bundle = json.loads((out/'input.json').read_text())
            self.assertEqual(set(bundle),{'taskId','originalTaskText','bindings','objectPaths','geometry','io'})
            self.assertEqual(set(bundle['geometry']['cube']),{'path','initialPose','localMin','localMax'})
            (out/'ours-misses-and-unknown-audit.md').write_text('old audit')
            with self.assertRaises(ValueError):
                verify_bundle(out)
            (out/'ours-misses-and-unknown-audit.md').unlink()
            (out/'input.json').write_text('{}')
            with self.assertRaises(ValueError):
                verify_bundle(out)
            manifest['io']['streams']['oldScores'] = {'value': [1,0]}
            write(metadata/'T01'/'manifest.json',manifest)
            with self.assertRaises(ValueError):
                build_bundle('T01',root/'leaky',reference=reference,metadata=metadata,geometry=geometry)
            self.assertFalse((root/'leaky').exists())


SOURCE = """from constants import LIMIT
def evaluate(task, facts, state):
    assert 'truth' not in facts and 'prediction' not in facts
    assert task.parameters['limit'] == LIMIT
    count = 0 if state is None else state['count']+1
    result = facts['initialSnapshot']['truth'] if facts['phase']=='reset' else facts['truthAfter']
    value = result['streams']['value']
    if value == 'error':
        raise RuntimeError('fixture error')
    success = None if value is None else count >= LIMIT and value > 0
    return {'state':{'count':count},'result':{'success':success,'terminated':success is True,
                                             'reward':None,'details':{}}}
"""


def sequence(values):
    def snapshot(i,v):
        return {'time':i*.1,'physicsStep':i,'streams':{'value':v}}
    snapshots = [snapshot(i,v) for i,v in enumerate(values)]
    result = [{'phase':'reset','initialSnapshot':{'observation':snapshots[0],'truth':snapshots[0]}}]
    for i,(a,b) in enumerate(zip(snapshots,snapshots[1:])):
        result.append({'phase':'transition','cycleId':i,'timeStart':a['time'],'timeEnd':b['time'],
                       'observation':a,'nextObservation':b,'truthBefore':a,'truthAfter':b,
                       'targetAction':{},'executedAction':{},'physicalSteps':1,'events':[]})
    return result


class ReplayTests(unittest.TestCase):
    def test_isolated_replay_resets_state_and_retains_unknown_error_and_termination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rubric, helper = root/'rubrics.py', root/'constants.py'
            rubric.write_text(SOURCE)
            helper.write_text('LIMIT = 2\n')
            task = {'parameters':{'limit':2}}
            cases = [dict(taskId='T01',caseId=str(i),truth=truth,sequence=sequence(values))
                     for i,(truth,values) in enumerate([
                       (True,[0,0,1,'error']), (False,[0,1]), (False,[0,None]), (True,[0,'error'])])]
            original = deepcopy(cases)
            before = (rubric.read_bytes(),helper.read_bytes())
            result = replay(rubric,task,cases,helpers=[helper])
            self.assertEqual([r['prediction'] for r in result['rows']],[True,False,None,None])
            self.assertEqual([r['classification'] for r in result['rows']],['Binary','Binary','Unknown','Error'])
            self.assertEqual(len(result['rows'][0]['trace']),3)
            self.assertEqual(result['rows'][1]['trace'][0]['state'],{'count':0})
            self.assertEqual(result['rows'][3]['error']['type'],'RuntimeError')
            self.assertEqual(cases,original)
            self.assertEqual((rubric.read_bytes(),helper.read_bytes()),before)
            self.assertEqual({p.name for p in root.iterdir()},{'rubrics.py','constants.py'})
            inline = replay(rubric,task,cases,helpers=[helper],isolated=False)
            self.assertEqual([r['prediction'] for r in inline['rows']],[True,False,None,None])

    def test_sidecars_are_current_only_and_context_is_preserved(self):
        import numpy as np
        from runtime.records import _array_reference
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = _array_reference(root,np.arange(100,dtype=np.float32))
            second = _array_reference(root,np.arange(100,dtype=np.float32)+100)
            original = {ref['ref']:(root/ref['ref']).read_bytes() for ref in (first,second)}
            source = root/'rubrics.py'
            source.write_text("""from pathlib import Path
import numpy as np
def evaluate(task,facts,state):
    assert facts['runtimeContext']['schema']=='sceneagent-rubric-context-v1'
    truth = facts['initialSnapshot']['truth'] if facts['phase']=='reset' else facts['truthAfter']
    ref = truth['streams']['value']['ref']
    visible = {str(p.relative_to(Path.cwd())) for p in Path.cwd().rglob('*.npy')}
    assert ref in visible
    assert len(visible)==(1 if facts['phase']=='reset' else 2)
    return {'state':None,'result':{'success':bool(np.load(ref).sum()>5000),
                                   'terminated':False,'reward':None,'details':{}}}
""")
            frames = sequence([first,second])
            context = {'schema':'sceneagent-rubric-context-v1','contactActorPaths':{},
                       'agentRobots':[],'agentActorPaths':[],'hasInstalledAgent':False}
            case = {'taskId':'T01','caseId':'arrays','truth':True,
                    'initialSnapshot':frames[0]['initialSnapshot'],'cycles':frames[1:],
                    'recordDirectory':str(root),'rubricContext':context}
            result = replay(source,{},[case])
            self.assertIs(result['rows'][0]['prediction'],True,result['rows'][0].get('error'))
            self.assertEqual({ref['ref']:(root/ref['ref']).read_bytes() for ref in (first,second)},original)

    def test_legacy_streamed_record_and_independent_label(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            frames = sequence([0,0,1])
            write(root/'fixture-facts-index.json',{'status':'collected','committedCycles':2,
                                                   'initialSnapshot':frames[0]['initialSnapshot']})
            raw = ''.join(json.dumps({k:v for k,v in frame.items() if k!='phase'})+'\n' for frame in frames[1:])
            (root/'fixture-facts.jsonl').write_text(raw)
            digest = hashlib.sha256(raw.encode()).hexdigest()
            labels = root/'labels'
            labels.mkdir()
            write(labels/'T01-old.json',{'taskId':'T01','caseId':'old','truth':True,'factsSha256':digest})
            rubric, helper = root/'rubrics.py', root/'constants.py'
            rubric.write_text(SOURCE)
            helper.write_text('LIMIT = 2\n')
            cases = prepare_cases([{'taskId':'T01','caseId':'old','recordDirectory':'.',
                                    'plannedRole':'negative'}],base=root,labels=labels)
            result = replay(rubric,{'parameters':{'limit':2}},cases,helpers=[helper])
            self.assertIs(result['rows'][0]['prediction'],True)
            self.assertEqual(result['rows'][0]['labelFactsSha256'],digest)
            self.assertEqual((root/'fixture-facts.jsonl').read_text(),raw)
            cases[0]['labelFactsSha256']='0'*64
            bad = replay(rubric,{'parameters':{'limit':2}},cases,helpers=[helper])
            self.assertEqual(bad['rows'][0]['status'],'replay_error')
            with self.assertRaises(ValueError):
                prepare_cases([{'taskId':'T01','caseId':'old','plannedRole':'positive'}],base=root)


if __name__ == '__main__':
    unittest.main()
