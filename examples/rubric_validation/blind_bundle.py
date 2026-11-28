"""SYSTEM_VERIFICATION_ONLY: export allowlisted, pre-scoring blind inputs."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re

GEOMETRY_FIELDS = {'path', 'initialPose', 'localMin', 'localMax', 'localHullVertices'}
# The I/O declaration may use native 'truth' terminology, but must not contain
# independent labels, scoring outputs, or test material at any nesting depth.
FORBIDDEN_KEY = re.compile(r'(?:score|prediction|truth|independent|expected|audit|rubric|caseid|'
                           r'testcase|fragment|trajectory|trace|label|reward|success|terminated)', re.I)
FORBIDDEN_TEXT = re.compile(r'ours-misses-and-unknown-audit|scores-primary|labels-primary|'
                            r'fixture-facts|test[_ -]?fragment|ground[_ -]?truth|\b(?:TP|TN|FP|FN)\s*=', re.I)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text())


def validate_no_leak(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if FORBIDDEN_KEY.search(key):
                raise ValueError(f'forbidden blind input key: {key}')
            validate_no_leak(item)
    elif isinstance(value, list):
        for item in value:
            validate_no_leak(item)
    elif isinstance(value, str) and FORBIDDEN_TEXT.search(value):
        raise ValueError('forbidden blind input content')


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n')


def validate_payload(payload):
    if set(payload) != {'taskId','originalTaskText','bindings','objectPaths','geometry','io'}:
        raise ValueError('blind payload contains unexpected fields')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', payload['taskId']):
        raise ValueError('invalid blind task identity')
    if not isinstance(payload['originalTaskText'], str) or not payload['originalTaskText'].strip():
        raise ValueError('missing original request')
    def vector(value, length):
        return (isinstance(value, list) and len(value) == length and
                all(type(x) in (int, float) and math.isfinite(x) for x in value))
    for name, item in payload['geometry'].items():
        if set(item)-GEOMETRY_FIELDS or item.get('path') != payload['objectPaths'].get(name):
            raise ValueError('invalid frozen geometry declaration')
        for key, length in (('initialPose',7), ('localMin',3), ('localMax',3)):
            if key in item and not vector(item[key],length):
                raise ValueError('non-numeric geometry summary')
        if 'localHullVertices' in item and not all(vector(v,3) for v in item['localHullVertices']):
            raise ValueError('invalid hull vertices')
    if any(not isinstance(path,str) for path in payload['objectPaths'].values()):
        raise ValueError('invalid object path')
    for reference in payload['bindings'].values():
        if isinstance(reference,str):
            continue
        if not isinstance(reference,dict) or set(reference) not in ({'objectId'},{'objectId','joint'},{'frame'}):
            raise ValueError('invalid entity binding')
        if not isinstance(reference.get('objectId',reference.get('frame')),str) or (
                'joint' in reference and reference['joint'] is not True):
            raise ValueError('invalid structured entity binding')
    if set(payload['io']) != {'schema','clock','streams','ports'}:
        raise ValueError('unexpected frozen I/O fields')
    validate_no_leak(payload)


def verify_bundle(output):
    output = Path(output)
    expected = {'input.json','SHA256.json','proof.json'}
    if set(p.name for p in output.iterdir()) != expected or any(
            (output/name).is_symlink() or not (output/name).is_file() for name in expected):
        raise ValueError('unexpected blind-bundle files')
    validate_payload(read_json(output/'input.json'))
    if read_json(output/'SHA256.json') != {'input.json': sha256(output/'input.json')}:
        raise ValueError('bundle digest mismatch')
    proof = read_json(output/'proof.json')
    if proof != {'scope':'SYSTEM_VERIFICATION_ONLY','blindLeakCheckPassed':True,
                 'manifestSha256':sha256(output/'SHA256.json')}:
        raise ValueError('invalid blind proof')
    return proof


def build_bundle(task_id, output, *, reference, metadata, geometry):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', task_id):
        raise ValueError('invalid task identity')
    original = [r['originalTaskText'] for r in read_json(reference) if r['id'] == task_id]
    if len(original) != 1 or not isinstance(original[0], str) or not original[0].strip():
        raise ValueError('unique original task request required')
    manifest = read_json(Path(metadata)/task_id/'manifest.json')
    geo = read_json(Path(geometry)/(task_id+'.json'))
    if geo['taskId'] != task_id or geo['revision'] != manifest['revision']:
        raise ValueError('geometry and frozen manifest identity mismatch')
    task, = manifest['tasks']
    io = manifest['io']
    if io != manifest['compiled']['io']:
        raise ValueError('frozen I/O declarations disagree')
    objects = {name: {key: value for key, value in item.items() if key in GEOMETRY_FIELDS}
               for name, item in geo['objects'].items()}
    paths = manifest['compiled']['bindings']['objectPaths']
    if any(name not in paths or item.get('path') != paths[name] for name, item in objects.items()):
        raise ValueError('geometry object path disagrees with frozen binding')
    payload = {'taskId': task_id, 'originalTaskText': original[0],
               'bindings': task['bindings'], 'objectPaths': paths, 'geometry': objects, 'io': io}
    validate_payload(payload)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    write_json(output/'input.json', payload)
    write_json(output/'SHA256.json', {'input.json': sha256(output/'input.json')})
    # Re-read the serialized payload and check exactly the files intended for sharing.
    validate_payload(read_json(output/'input.json'))
    if set(p.name for p in output.iterdir()) != {'input.json', 'SHA256.json'}:
        raise ValueError('unexpected blind-bundle files')
    if read_json(output/'SHA256.json') != {'input.json': sha256(output/'input.json')}:
        raise ValueError('bundle digest mismatch')
    write_json(output/'proof.json', {'scope': 'SYSTEM_VERIFICATION_ONLY', 'blindLeakCheckPassed': True,
                                     'manifestSha256': sha256(output/'SHA256.json')})
    verify_bundle(output)
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('taskId')
    parser.add_argument('output', type=Path)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--geometry', type=Path, required=True)
    args = parser.parse_args()
    print(build_bundle(args.taskId, args.output, reference=args.reference,
                       metadata=args.metadata, geometry=args.geometry))
