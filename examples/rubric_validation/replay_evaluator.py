"""SYSTEM_VERIFICATION_ONLY: replay immutable facts using trusted local grading code."""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from metrics import metrics


def sha(value):
    return hashlib.sha256(value).hexdigest()


def json_bytes(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode()


def read_json(path):
    return json.loads(Path(path).read_text())


def record_sequence(case):
    """Read native v6 episodes or the original streamed fixture format."""
    from runtime.records import read_transitions, reset_facts, cycle_facts
    directory = Path(case['recordDirectory']).resolve()
    if 'collectionReceipt' in case:
        receipt = read_json(case['collectionReceipt'])
        if receipt['status'] != 'collected' or not receipt['sourceUnchanged']:
            raise ValueError('original collection receipt is incomplete')
    fixture_index = directory/'fixture-facts-index.json'
    if fixture_index.is_file():
        index = read_json(fixture_index)
        raw = (directory/'fixture-facts.jsonl').read_bytes()
        rows = [json.loads(line) for line in raw.splitlines()]
        if index['status'] != 'collected' or len(rows) != index['committedCycles']:
            raise ValueError('incomplete streamed fixture')
        previous = index['initialSnapshot']['truth']
        for i, row in enumerate(rows):
            if (row['cycleId'] != i or row['truthBefore'] != previous or row['timeStart'] != previous['time']
                    or row['timeEnd'] <= row['timeStart'] or
                    row['truthAfter']['physicsStep'] <= previous['physicsStep']):
                raise ValueError('streamed fixture boundary discontinuity')
            previous = row['truthAfter']
    else:
        rows, index, tail = read_transitions(directory)
        raw = (directory/'transitions.jsonl').read_bytes()
        if tail:
            raise ValueError('record has uncommitted tail')
    stop = case.get('stopCycleExclusive', len(rows))
    if type(stop) is not int or not 0 <= stop <= len(rows):
        raise ValueError('invalid frozen prefix boundary')
    if 'labelFactsSha256' in case:
        original_digest = sha(raw)
        if 'stopCycleExclusive' in case:
            original_digest = sha(json.dumps({
                'startCycleInclusive': 0, 'stopCycleExclusive': stop,
                'originalRecordSha256': original_digest,
                'scope': 'Actual contiguous reset-prefix; no states/commands synthesized.'
            }, sort_keys=True).encode())
        if original_digest != case['labelFactsSha256']:
            raise ValueError('independent label and physical record digest differ')
    # Native records store shared runtime context once in the index. Rebuild
    # only the physical projection, never expose saved grades to the candidate.
    context = index.get('rubricContext')
    initial = reset_facts(index['initialSnapshot'], context) if context is not None else reset_facts(index['initialSnapshot'])
    frames = [initial] + [cycle_facts(row, context) if context is not None else cycle_facts(row)
                          for row in rows[:stop]]
    return frames, directory


def normalize(case):
    from runtime.records import reset_facts, cycle_facts
    if 'sequence' in case:
        frames = [frame.get('facts', frame) for frame in case['sequence']]
        directory = Path(case['recordDirectory']).resolve() if 'recordDirectory' in case else None
    elif 'initialSnapshot' in case and 'cycles' in case:
        context = case.get('rubricContext')
        frames = [reset_facts(case['initialSnapshot'], context) if context is not None else reset_facts(case['initialSnapshot'])]
        frames += [cycle_facts(row, context) if context is not None else cycle_facts(row) for row in case['cycles']]
        directory = Path(case['recordDirectory']).resolve() if 'recordDirectory' in case else None
    else:
        frames, directory = record_sequence(case)
    if not frames or frames[0]['phase'] != 'reset':
        raise ValueError('a replay needs one initial reset')
    reset_keys = {'phase', 'initialSnapshot', 'runtimeContext'}
    transition_keys = {'phase', 'cycleId', 'timeStart', 'timeEnd', 'observation',
                       'nextObservation', 'targetAction', 'executedAction', 'physicalSteps',
                       'events', 'truthBefore', 'truthAfter', 'physicalSamples', 'runtimeContext'}
    if set(frames[0]) - reset_keys or set(frames[0]['initialSnapshot']) != {'observation', 'truth'}:
        raise ValueError('reset contains non-physical fields')
    previous = frames[0]['initialSnapshot']['truth']['time']
    if not math.isfinite(previous):
        raise ValueError('nonfinite reset clock')
    for frame in frames[1:]:
        if set(frame) - transition_keys:
            raise ValueError('transition contains non-physical fields')
        if (frame['phase'] != 'transition' or not math.isclose(frame['timeStart'], previous, rel_tol=0., abs_tol=1e-9)
                or not math.isfinite(frame['timeEnd']) or frame['timeEnd'] <= frame['timeStart']):
            raise ValueError('non-contiguous physical sequence')
        previous = frame['timeEnd']
    return frames, directory


def validated_result(value):
    from runtime.worker import validate_rubric_output
    validate_rubric_output(value)
    # Also detach state/result from any mutable values held by source code.
    return json.loads(json_bytes(value))


def evaluate_case(payload):
    """Executed with a fresh source module and private state for each case."""
    started = time.monotonic()
    output = {'status': 'scoring_error', 'prediction': None, 'trace': [], 'firstSuccessTime': None}
    old_cwd, old_path = Path.cwd(), sys.path[:]
    old_modules = set(sys.modules)
    workspace = None
    module_name = None
    original_module = None
    try:
        with tempfile.TemporaryDirectory(prefix='rubric-replay-') as temporary:
            workspace = Path(temporary)
            sources = workspace/'sources'
            arrays = workspace/'facts'
            arrays.mkdir()
            for name, source in payload['sources'].items():
                path = sources/name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source)
            from runtime.records import array_references, read_array, expose_array
            visible = {}
            known_refs = {}
            os.chdir(arrays)
            sys.path.insert(0, str(sources))
            entry = sources/payload['sourceRef']
            module_name = payload['sourceRef'].removesuffix('.py').replace('/', '.')
            spec = importlib.util.spec_from_file_location(module_name, entry)
            module = importlib.util.module_from_spec(spec)
            original_module = sys.modules.get(module_name)
            sys.modules[module_name] = module
            state = None
            with redirect_stdout(sys.stderr):
                spec.loader.exec_module(module)
                for frame in payload['frames']:
                    # Grant only the arrays in the current facts, never future
                    # frames. Each copy has its own verified content identity.
                    current = {}
                    for ref in array_references(frame):
                        name = ref['ref']
                        if name in known_refs and known_refs[name] != ref:
                            raise ValueError('conflicting sidecar identity')
                        known_refs[name] = ref
                        current[name] = ref
                    for name in visible.keys() - current.keys():
                        (arrays/name).unlink()
                    for name, ref in current.items():
                        if payload['recordDirectory'] is None:
                            raise ValueError('array reference requires recordDirectory')
                        original = Path(payload['recordDirectory'])
                        read_array(original, ref)
                        expose_array(original, arrays, ref)
                        read_array(arrays, ref)
                    visible = current
                    t = (frame['initialSnapshot']['truth']['time'] if frame['phase'] == 'reset'
                         else frame['timeEnd'])
                    result = validated_result(module.evaluate(SimpleNamespace(**deepcopy(payload['task'])),
                                                              deepcopy(frame), deepcopy(state)))
                    state = result['state']
                    output['trace'].append({'time': t, **result})
                    if result['result']['success'] is True and output['firstSuccessTime'] is None:
                        output['firstSuccessTime'] = t
                    if result['result']['terminated']:
                        break
            last = output['trace'][-1]['result']
            output.update(status='scored', prediction=last['success'], reward=last['reward'])
    except Exception as exc:
        output['error'] = {'type': type(exc).__name__, 'message': str(exc), 'traceback': traceback.format_exc()}
    finally:
        os.chdir(old_cwd)
        sys.path[:] = old_path
        for name in set(sys.modules) - old_modules:
            module_path = getattr(sys.modules[name], '__file__', None)
            if workspace is not None and module_path and Path(module_path).is_relative_to(workspace):
                del sys.modules[name]
        if original_module is not None:
            sys.modules[module_name] = original_module
        output['elapsedSeconds'] = time.monotonic() - started
    return output


def source_closure(rubrics, helpers):
    rubrics = Path(rubrics).resolve()
    paths = [rubrics, *[Path(h).resolve() for h in helpers]]
    closure = {}
    for path in paths:
        name = path.relative_to(rubrics.parent).as_posix()
        closure[name] = path.read_bytes().decode('utf-8')
    return rubrics.name, closure


def replay(rubrics, task, cases, *, helpers=(), isolated=True, timeout=60):
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('timeout must be finite and positive')
    if len({case['taskId'] for case in cases}) > 1:
        raise ValueError('one frozen task per replay; select a taskId first')
    source_ref, sources = source_closure(rubrics, helpers)
    rows = []
    seen = set()
    for case in cases:
        identity = (case['taskId'], case['caseId'])
        if identity in seen:
            raise ValueError('duplicate task/case identity')
        seen.add(identity)
        row = {'taskId': identity[0], 'caseId': identity[1], 'truth': case['truth']}
        start = time.monotonic()
        try:
            frames, directory = normalize(case)
            row['factsSha256'] = sha(json_bytes(frames))
            if 'labelFactsSha256' in case:
                if 'sequence' in case or 'initialSnapshot' in case:
                    if row['factsSha256'] != case['labelFactsSha256']:
                        raise ValueError('independent label and normalized facts digest differ')
                row['labelFactsSha256'] = case['labelFactsSha256']
            payload = {'sourceRef': source_ref, 'sources': sources, 'task': task, 'frames': frames,
                       'recordDirectory': str(directory) if directory is not None else None}
            if isolated:
                process = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--worker'],
                                         input=json_bytes(payload), capture_output=True, timeout=timeout,
                                         cwd=ROOT, check=True)
                scored = json.loads(process.stdout)
            else:
                scored = evaluate_case(payload)
            row.update(scored)
        except Exception as exc:
            row.update(status='replay_error', prediction=None, elapsedSeconds=time.monotonic()-start,
                       error={'type': type(exc).__name__, 'message': str(exc)})
        row['classification'] = ('Error' if row['status'] != 'scored' else 'Unknown'
                                 if row['prediction'] is None else 'Binary')
        rows.append(row)
    runtime_paths = [ROOT/'runtime'/name for name in ('records.py','worker.py','rubric_helpers.py')]
    return {'scope': 'SYSTEM_VERIFICATION_ONLY', 'sourceDigests': {k: sha(v.encode()) for k, v in sources.items()},
            'runtimeDigests': {p.name: sha(p.read_bytes()) for p in runtime_paths if p.is_file()},
            'taskSha256': sha(json_bytes(task)), 'rows': rows, 'metrics': metrics(rows)}


def prepare_cases(cases, *, base, labels=None, study=None):
    """Resolve original plan entries and join independent labels outside scoring."""
    prepared = deepcopy(cases)
    for case in prepared:
        if labels is not None:
            label = read_json(Path(labels)/f"{case['taskId']}-{case['caseId']}.json")
            if (label['taskId'], label['caseId']) != (case['taskId'], case['caseId']):
                raise ValueError('independent label identity mismatch')
            if 'truth' in case and case['truth'] != label['truth']:
                raise ValueError('independent label conflict')
            case['truth'] = label['truth']
            if 'factsSha256' in label:
                case['labelFactsSha256'] = label['factsSha256']
        if 'truth' not in case:
            raise ValueError('independent truth is required; never infer from plannedRole')
        if 'recordDirectory' not in case and 'sequence' not in case and 'initialSnapshot' not in case:
            if case.get('acquisition') == 'reuse_candidate':
                case['recordDirectory'] = case['episodePath']
            else:
                if 'runPath' in case:
                    run = Path(base)/case['runPath']
                else:
                    job = case['job']
                    if study is None:
                        raise ValueError('original collection jobs require --study or recordDirectory')
                    run = Path(study)/'runs'/f"{job['taskId']}-{job['caseId']}-{job['seed']}-{job['attempt']}"
                case['collectionReceipt'] = str((run/'receipt.json').resolve())
                case['recordDirectory'] = str((run if (run/'fixture-facts-index.json').exists() else run/'episode').resolve())
        if 'recordDirectory' in case:
            case['recordDirectory'] = str((Path(base)/case['recordDirectory']).resolve())
    return prepared


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rubrics', type=Path)
    parser.add_argument('task', type=Path, help='frozen task object JSON')
    parser.add_argument('sequences', type=Path, help='list of cases or object with cases')
    parser.add_argument('--helper', type=Path, action='append', default=[])
    parser.add_argument('--timeout', type=float, default=60)
    parser.add_argument('--labels', type=Path, help='independent legacy label JSON directory')
    parser.add_argument('--study', type=Path, help='original study root containing runs/ for legacy plans')
    parser.add_argument('--task-id', help='select one task from an original multi-task plan')
    parser.add_argument('--in-process', action='store_true', help='trusted stateless-module debugging only')
    args = parser.parse_args()
    data = read_json(args.sequences)
    cases = data['cases'] if isinstance(data, dict) else data
    if args.task_id:
        cases = [case for case in cases if case['taskId'] == args.task_id]
        if not cases:
            raise ValueError('selected taskId has no cases')
    cases = prepare_cases(cases, base=args.sequences.resolve().parent, labels=args.labels, study=args.study)
    result = replay(args.rubrics, read_json(args.task), cases, helpers=args.helper,
                    isolated=not args.in_process, timeout=args.timeout)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    if sys.argv[1:] == ['--worker']:
        print(json.dumps(evaluate_case(json.load(sys.stdin)), allow_nan=False))
    else:
        main()
