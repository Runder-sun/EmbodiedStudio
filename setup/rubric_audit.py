"""Read-only rubric diagnostics over a published episode's committed physical prefix."""
from collections import Counter
import hashlib
import inspect
from itertools import chain
import json
import math
from pathlib import Path
import re
import sys


def _valid_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', value):
        raise ValueError('invalid project, episode or revision id')
    return value


def _plain(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError('invalid frozen file: '+str(path))
    return path


def _digest(path):
    with _plain(path).open('rb') as stream:
        checksum = hashlib.sha256()
        for block in iter(lambda: stream.read(1024*1024), b''):
            checksum.update(block)
    return checksum.hexdigest()


def _runtime_path(root, build):
    reference = build.get('runtimeSnapshotRef')
    if reference is None:
        # Local callers and older records may use the installed runtime.
        return Path(__file__).resolve().parent.parent if '__file__' in globals() else None
    if not re.fullmatch(r'runtime/[a-f0-9]{64}', reference):
        raise ValueError('invalid frozen runtime reference')
    snapshot = root/reference
    if snapshot.resolve() != snapshot or (snapshot/'runtime').resolve() != snapshot/'runtime':
        raise ValueError('redirected frozen runtime')
    checksum = hashlib.sha256()
    for path in sorted((snapshot/'runtime').iterdir()):
        if path.suffix == '.py' or path.name == 'motion-dependencies.json':
            checksum.update(path.name.encode())
            checksum.update(_plain(path).read_bytes())
    if checksum.hexdigest() != snapshot.name:
        raise ValueError('frozen runtime source differs')
    return snapshot


def _detail_type(value):
    if type(value) is bool:
        return 'bool'
    if type(value) is int or type(value) is float and math.isfinite(value):
        return 'number'
    return {dict: 'object', list: 'array', str: 'string', type(None): 'null'}.get(type(value), 'nonfinite')


def _diagnostics(rows):
    stats, runs, windows, blockers = {}, {}, [], Counter()
    active = None
    for row in rows:
        cycle = row['cycleId']
        result = row['rubricResult']
        details = result.get('details')
        details = details if isinstance(details, dict) else {}
        passing, blocking = [], []
        for key in runs.keys()-details.keys():
            runs[key] = 0
        for key, value in details.items():
            kind = _detail_type(value)
            stat = stats.setdefault(key, {}).setdefault(kind, {'type': kind})
            if kind == 'bool':
                stat.setdefault('trueCycles', 0)
                stat.setdefault('falseCycles', 0)
                stat['trueCycles' if value else 'falseCycles'] += 1
                runs[key] = runs.get(key, 0)+1 if value else 0
                stat['longestTrueRun'] = max(stat.get('longestTrueRun', 0), runs[key])
                stat['finalValue'] = value
            elif kind == 'number':
                stat.update(min=min(stat.get('min', value), value), max=max(stat.get('max', value), value), finalValue=value)
            if kind == 'bool':
                (passing if value else blocking).append(key)
            elif key in runs:
                runs[key] = 0
        passing.sort()
        blocking.sort()
        if result['success'] is True or len(passing) < 2 or not 1 <= len(blocking) <= 2:
            active = None
            continue
        blockers.update(blocking)
        if active is not None and active['blockingKeys'] == blocking and active['endCycle']+1 == cycle:
            active.update(endCycle=cycle, endTime=row['timeEnd'], cycleCount=active['cycleCount']+1)
        else:
            active = {'startCycle': cycle, 'endCycle': cycle, 'cycleCount': 1,
                      'startTime': row['timeStart'], 'endTime': row['timeEnd'],
                      'blockingKeys': blocking, 'passingKeys': passing,
                      'sampleDetails': {key: value for key, value in details.items() if _detail_type(value) in ('bool', 'number')}}
            windows.append(active)
    windows.sort(key=lambda window: (-window['cycleCount'], window['startCycle']))
    details = {key: next(iter(kinds.values())) if len(kinds) == 1 else
               {'type': 'mixed', 'types': sorted(kinds), 'stats': kinds} for key, kinds in stats.items()}
    return details, windows[:10], [{'key': key, 'cycleCount': count} for key, count in
                                 sorted(blockers.items(), key=lambda item: (-item[1], item[0]))]


def _first_success(initial, rows):
    if initial['success'] is True:
        return -1  # Reset precedes committed cycle zero.
    return next((row['cycleId'] for row in rows if row['rubricResult']['success'] is True), None)


def _facts(function, value, index):
    if 'rubricContext' in index:
        context = index['rubricContext']
        signature = inspect.signature(function)
        try:
            signature.bind(value, context)
        except TypeError:
            # Older frozen runtimes have no context argument.
            try:
                signature.bind(value, rubric_context=context)
            except TypeError:
                return function(value)
            return function(value, rubric_context=context)
        return function(value, context)
    return function(value)


def _compare(candidate, task, directory, manifest, index, rows, original):
    from runtime import worker, records
    if not isinstance(candidate, dict) or set(candidate) != {'sourceRef', 'helperRefs', 'sourceFiles', 'sourceDigests'}:
        raise ValueError('candidate requires an independent source snapshot and complete digest closure')
    files, digests = candidate['sourceFiles'], candidate['sourceDigests']
    if not isinstance(files, dict) or not isinstance(digests, dict) or set(files) != set(digests) or any(
            not isinstance(source, str) or hashlib.sha256(source.encode()).hexdigest() != digests[name]
            for name, source in files.items()):
        raise ValueError('candidate rubric source digest mismatch')
    selected = worker.source_closure({key: candidate[key] for key in ('sourceRef', 'helperRefs')}, files, digests)
    if set(selected['sourceFiles']) != set(files):
        raise ValueError('candidate snapshot must contain exactly its declared closure')
    descriptor = {key: selected[key] for key in ('sourceRef', 'sourceDigest', 'helperDigests')}
    session = worker.RubricSession(task, selected, max_seconds=manifest.get('limits', {}).get('rubricSeconds', 30),
                                   record_root=directory)
    first_success, divergence_cycle, divergence = None, None, None
    count = 0
    try:
        for row in chain([None], rows):
            if row is None:
                phase, cycle = 'reset', -1
                facts = _facts(records.reset_facts, index['initialSnapshot'], index)
                saved = index['initialRubric']['result']
            else:
                phase, cycle = 'transition', row['cycleId']
                facts = _facts(records.cycle_facts, row, index)
                saved = row['rubricResult']
            staged = session.preview(phase, facts)
            session.accept(staged)
            result = staged['result']
            count += int(row is not None)
            if first_success is None and result['success'] is True:
                first_success = cycle
            if divergence is None and json.dumps(saved, sort_keys=True) != json.dumps(result, sort_keys=True):
                divergence_cycle = cycle
                divergence = {'original': saved, 'candidate': result}
            if result['terminated']:
                break
    finally:
        session.close()
    return {'readOnlyDiagnostic': True, 'originalReceiptUnchanged': True, 'candidate': descriptor,
            'originalSuccess': original['success'], 'candidateSuccess': result['success'],
            'originalFirstSuccessCycle': original['firstSuccessCycle'], 'candidateFirstSuccessCycle': first_success,
            'firstDivergenceCycle': divergence_cycle, 'firstDivergence': divergence,
            'evaluatedCycles': count, 'finalCandidateResult': result}


def audit_episode(root, project_id, episode_id, candidate_rubric=None):
    root = Path(root).resolve()
    project = root/'projects'/_valid_id(project_id)
    directory = project/'episodes'/_valid_id(episode_id)
    manifest_path = _plain(directory/'manifest.json')
    manifest = json.loads(manifest_path.read_bytes())
    if (manifest['projectId'] != project_id or manifest['episodeId'] != episode_id
            or manifest['artifacts']['manifest'] != str(manifest_path.relative_to(root))):
        raise ValueError('episode identity mismatch')
    revision = _valid_id(manifest['revision'])
    build_path = _plain(project/'revisions'/revision/'manifest.json')
    build = json.loads(build_path.read_bytes())
    if (build.get('projectId') != project_id or build.get('revision') != revision
            or build['artifacts']['manifest'] != str(build_path.relative_to(root))
            or manifest.get('manifestRef', build['artifacts']['manifest']) != build['artifacts']['manifest']):
        raise ValueError('frozen build identity mismatch')
    snapshot = _runtime_path(root, build)
    # In-process callers may already be using the current runtime (including mocked sessions).
    if '__file__' in globals() and 'runtime.records' in sys.modules:
        snapshot = Path(sys.modules['runtime.records'].__file__).resolve().parent.parent
    old_path, old_bytecode = sys.path[:], sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    if snapshot is not None:
        sys.path.insert(0, str(snapshot))
    try:
        from runtime import records
        records.validate_publication(manifest, root)
        records.validate_publication(build, root)
        for label, filename in (('records', 'records.json'), ('transitions', 'transitions.jsonl')):
            path = directory/filename
            if (manifest['artifacts'][label] != str(path.relative_to(root))
                    or _digest(path) != manifest['artifactDigests'][label]):
                raise ValueError('published recording changed: '+filename)
        rows, index, _ = records.read_transitions(directory)
        initial = index['initialRubric']['result']
        final = manifest.get('result', index['lastResult'])
        status = manifest.get('scoreStatus', 'unavailable' if final is None else
                              (rows[-1] if rows else index['initialRubric'])['scoreStatus'])
        original = {'success': final['success'] if final is not None else None,
                    'terminated': index['terminated'], 'reward': final['reward'] if final is not None else None,
                    'firstSuccessCycle': _first_success(initial, rows)}
        stats, windows, blockers = _diagnostics(rows)
        report = {'readOnlyDiagnostic': True, 'originalReceiptUnchanged': True,
                  'episode': {'projectId': project_id, 'episodeId': episode_id, 'revision': revision,
                              'taskId': manifest['taskId'], 'committedCycles': index['committedCycles'],
                              'scoreStatus': status, 'originalOutcome': original},
                  'detailStats': stats, 'nearMisses': windows, 'topBlockers': blockers}
        if candidate_rubric is not None:
            from runtime.scene import Task
            task = next((Task(**value) for value in build['tasks'] if value['id'] == manifest['taskId']), None)
            if task is None:
                raise ValueError('selected task is absent from the frozen build')
            # Robot installation may append camera recording views; the sealed episode retains the effective declaration.
            if 'recording' in manifest:
                task.recording = manifest['recording']
            report['candidateComparison'] = _compare(candidate_rubric, task, directory, manifest, index, rows, original)
        return report
    finally:
        sys.path[:] = old_path
        sys.dont_write_bytecode = old_bytecode


if __name__ == '__main__':
    request = json.load(sys.stdin)
    print(json.dumps(audit_episode(request['root'], request['projectId'], request['episodeId'],
                                   request.get('candidateRubric')), ensure_ascii=False, allow_nan=False))
