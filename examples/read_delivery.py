"""Read producer-owned exports. No conversion, installation or task-quality decision."""
from pathlib import Path
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import subprocess
from contextlib import contextmanager


def relative(value):
    if (not isinstance(value, str) or not value or '\\' in value
            or value.startswith('/') or any(p in ('', '.', '..') for p in value.split('/'))):
        raise ValueError('delivery requires a plain relative path')
    return Path(value)


def plain(root, name):
    path = root/relative(name)
    if any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)):
        raise ValueError('delivery cannot contain symlinks')
    return path


@contextmanager
def open_plain(root, name):
    """Resolve every producer-controlled component through held directory descriptors."""
    plain(root, name)
    descriptors = []
    try:
        try:
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            descriptors.append(descriptor)
            parts = relative(name).parts
            for part in parts[:-1]:
                descriptor = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                descriptors.append(descriptor)
            descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        except OSError as error:
            raise ValueError('delivery file cannot be opened without following links: '+str(name)) from error
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise ValueError('delivery requires a regular file')
        with os.fdopen(descriptor, 'rb') as stream:
            yield stream
    finally:
        for descriptor in reversed(descriptors): os.close(descriptor)


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            value.update(block)
    return value.hexdigest()


def _archive_name(project_id, ref, kind=None, expected=None):
    if not isinstance(ref, str):
        raise ValueError('archive reference must be a path string')
    if ref.startswith('projects/'):
        prefix = 'projects/'+project_id+'/'
        if not ref.startswith(prefix): raise ValueError('archive reference belongs to another project')
        ref = ref[len(prefix):]
    match = re.fullmatch(r'\.trace/(sources|inputs)/([a-f0-9]{64})\.json', ref)
    if not match or kind is not None and match[1] != kind:
        raise ValueError('archive reference requires its exact source/input path')
    if expected is not None and expected != match[2]:
        raise ValueError('archive declared hash differs from its reference')
    return ref


def _archive_refs(project_id, value):
    if isinstance(value, list):
        for item in value: yield from _archive_refs(project_id, item)
    elif isinstance(value, dict):
        if value.get('type') == 'source_snapshot':
            if not isinstance(value.get('sourceHash'), str) or not re.fullmatch('[a-f0-9]{64}', value['sourceHash']):
                raise ValueError('source snapshot hash is missing or invalid')
            yield _archive_name(project_id, value.get('snapshotRef'), 'sources', value['sourceHash'])
            previous = value.get('previousSourceHash')
            if previous is not None:
                if not isinstance(previous, str): raise ValueError('previous source hash must be a string')
                yield _archive_name(project_id, '.trace/sources/'+previous+'.json')
        elif value.get('type') == 'input_snapshot':
            if not isinstance(value.get('inputHash'), str) or not re.fullmatch('[a-f0-9]{64}', value['inputHash']):
                raise ValueError('input snapshot hash is missing or invalid')
            yield _archive_name(project_id, value.get('snapshotRef'), 'inputs', value['inputHash'])
        for key, item in value.items():
            if key in ('snapshotRef', 'inputRef', 'instructionsRef', 'beforeSourceRef', 'afterSourceRef') and item is not None:
                declared_input = key == 'inputRef' and value.get('type') == 'native_input'
                declared_instructions = key == 'instructionsRef' and value.get('kind') == 'native_turn_input'
                if declared_input or declared_instructions or isinstance(item, str) and '.trace' in item.split('/'):
                    name = _archive_name(project_id, item, 'inputs' if key in ('inputRef', 'instructionsRef') else None)
                    expected = None
                    if key in ('snapshotRef', 'inputRef'):
                        expected = value.get('inputHash', value.get('snapshotHash')) if '/inputs/' in name else value.get('sourceHash')
                    elif key in ('beforeSourceRef', 'afterSourceRef'):
                        expected = value.get(key.replace('Ref', 'Hash'))
                    yield _archive_name(project_id, name, expected=expected)
            elif key not in ('sourceFiles', 'beforeSources', 'afterSources') and isinstance(item, (dict, list)):
                yield from _archive_refs(project_id, item)


def _archive_content(name, data):
    value = json.loads(data)
    if not isinstance(value, dict): raise ValueError('archive must contain an object')
    sha = Path(name).stem
    if name.startswith('.trace/inputs/'):
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError('input archive byte hash mismatch: '+name)
    else:
        files = value.get('sourceFiles')
        if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
            raise ValueError('sourceFiles must contain file names and text')
        actual = hashlib.sha256(json.dumps(files, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        if value.get('sourceHash') != sha or actual != sha:
            raise ValueError('source hash mismatch: '+name)
    return value


def _archive_closure(project_id, values, read):
    # Both readers run as standalone sources remotely; keep these archive semantics identical.
    pending = set()
    for value in values: pending.update(_archive_refs(project_id, value))
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen: continue
        value = _archive_content(name, read(name))
        seen.add(name)
        if name.startswith('.trace/inputs/'):
            pending.update(set(_archive_refs(project_id, value))-seen)
    return dict(scope='raw_prefix_source_input_archives', complete=True, archiveCount=len(seen),
                sourceCount=sum(name.startswith('.trace/sources/') for name in seen),
                inputCount=sum(name.startswith('.trace/inputs/') for name in seen))


def required_outputs(binding):
    outputs = binding.get('requiredOutputs', ['generation', 'demonstrations', 'evaluation'])
    if (not isinstance(outputs, list) or any(not isinstance(value, str) for value in outputs)
            or len(outputs) != len(set(outputs)) or set(outputs) not in (
                {'generation', 'demonstrations', 'evaluation'}, {'generation', 'evaluation'}, {'demonstrations'})):
        raise ValueError('unsupported produced artifact output scope')
    if 'videoOnly' in binding and (binding['videoOnly'] is not True or 'demonstrations' not in outputs):
        raise ValueError('video-only delivery requires robot execution')
    if 'requiredOutputs' in binding or 'environmentRefs' in binding:
        refs = binding.get('environmentRefs')
        if not isinstance(refs, list) or not refs:
            raise ValueError('selected output binding requires environment references')
        revisions = []
        for row in refs:
            if (not isinstance(row, dict) or len(relative(row.get('revision')).parts) != 1
                    or row.get('split') not in (None, 'train', 'validation', 'test')):
                raise ValueError('invalid selected environment reference')
            revisions.append(row['revision'])
        if len(revisions) != len(set(revisions)):
            raise ValueError('selected environment revisions must have one split each')
    return outputs


def _manifest(directory, sha256, binding, episodes):
    with open_plain(directory, 'manifest.json') as stream: data = stream.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError('produced manifest digest differs')
    manifest = json.loads(data)
    if (manifest.get('schema') != 'sceneagent-produced-artifacts-v1'
            or manifest.get('binding') != binding or manifest.get('episodes') != episodes):
        raise ValueError('produced manifest source or selected episodes differ')
    required_outputs(binding)
    files = manifest.get('files')
    if not isinstance(files, list) or not files:
        raise ValueError('produced manifest lacks its file closure')
    names = set()
    for row in files:
        name = str(relative(row['path']))
        if (name in names or name == 'manifest.json' or re.fullmatch('read-[a-f0-9]{64}\\.json', name)
                or type(row.get('bytes')) is not int or row['bytes'] < 0
                or not re.fullmatch('[a-f0-9]{64}', row.get('sha256', ''))):
            raise ValueError('invalid or duplicate produced file declaration')
        names.add(name)
    return manifest


def _generation_archives(directory, manifest, project=None):
    if 'generation' not in required_outputs(manifest['binding']): return None
    products = manifest.get('products')
    generated = products.get('generation') if isinstance(products, dict) else None
    if not isinstance(generated, dict): raise ValueError('required generation product is missing')
    files = {row['path']: row for row in manifest['files']}
    raw_name = str(relative(generated.get('rawTrace')))
    if raw_name not in files: raise ValueError('raw trace is absent from file closure')
    archive_root = generated.get('archiveRoot')
    if archive_root is not None: archive_root = relative(archive_root)
    def read(name):
        if archive_root is None: raise ValueError('referenced archives require generation.archiveRoot')
        packaged = (archive_root/name).as_posix()
        if packaged not in files: raise ValueError('referenced archive is absent from file closure: '+name)
        def data(root, ref):
            with open_plain(root, ref) as stream:
                before = os.fstat(stream.fileno()); value = stream.read(); after = os.fstat(stream.fileno())
            identity = lambda v: (v.st_dev, v.st_ino, v.st_size, v.st_mtime_ns, v.st_ctime_ns)
            if identity(before) != identity(after): raise ValueError('archive changed while reading: '+ref)
            return value
        value = data(directory, packaged); row = files[packaged]
        if len(value) != row['bytes'] or hashlib.sha256(value).hexdigest() != row['sha256']:
            raise ValueError('archive differs from its file declaration: '+name)
        if project is not None and value != data(project, name):
            raise ValueError('archive differs from the original project bytes: '+name)
        return value
    digest = hashlib.sha256(); size = 0
    def rows():
        nonlocal size
        with open_plain(directory, raw_name) as stream:
            for line in stream:
                if not line.endswith(b'\n'): raise ValueError('raw trace must end at a complete line')
                digest.update(line); size += len(line)
                row = json.loads(line)
                if not isinstance(row, dict): raise ValueError('raw trace events must be objects')
                yield row
    closure = _archive_closure(manifest['binding']['projectId'], rows(), read)
    trace = manifest.get('trace')
    if not isinstance(trace, dict) or type(trace.get('bytes')) is not int or size <= 0 or trace['bytes'] != size or trace.get('sha256') != digest.hexdigest():
        raise ValueError('raw trace differs from its exact prefix declaration')
    if project is not None:
        remaining, value, last = trace['bytes'], hashlib.sha256(), b''
        with open_plain(project, 'generation-trace.jsonl') as stream:
            while remaining:
                block = stream.read(min(1024*1024, remaining))
                if not block: raise ValueError('exported trace extends beyond captured facts')
                remaining -= len(block); value.update(block); last = block[-1:]
        if value.hexdigest() != trace['sha256'] or last != b'\n':
            raise ValueError('exported trace is not a complete-line prefix of captured facts')
    return closure


def _file_stamp(info):
    return [info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns]


def verify(directory, sha256, binding, episodes, *, project=None, witnesses=None):
    manifest = _manifest(directory, sha256, binding, episodes)
    for row in manifest['files']:
        name = row['path']
        with open_plain(directory,name) as stream:
            stamp = _file_stamp(os.fstat(stream.fileno()))
            if stamp[2] != row['bytes']:
                raise ValueError('produced file size differs: '+name)
            if witnesses is None or witnesses.get(name) != stamp:
                value = hashlib.sha256()
                for block in iter(lambda: stream.read(1024*1024), b''): value.update(block)
                if value.hexdigest() != row['sha256']: raise ValueError('produced file differs: '+name)
            if _file_stamp(os.fstat(stream.fileno())) != stamp or _file_stamp((directory/name).lstat()) != stamp:
                raise ValueError('produced file changed during verification: '+name)
            if witnesses is not None: witnesses[name] = stamp
    _generation_archives(directory, manifest, project)
    return manifest


def copy_verified_input(incoming, outgoing, expected):
    """Clone extents when supported. A producer can still edit its working copy independently."""
    import fcntl
    before = os.fstat(incoming.fileno())
    if not stat.S_ISREG(before.st_mode) or before.st_size != expected['bytes']:
        raise ValueError('produced source is not the declared regular file')
    cloned = False
    if outgoing is not None and sys.platform.startswith('linux'):
        try:
            fcntl.ioctl(outgoing.fileno(), getattr(fcntl, 'FICLONE', 0x40049409), incoming.fileno())
            cloned = True
        except OSError as error:
            if error.errno not in (errno.ENOTTY, errno.EOPNOTSUPP, errno.EXDEV, errno.EINVAL, errno.ENOSYS):
                raise
    value = hashlib.sha256()
    stream = outgoing if cloned else incoming
    for block in iter(lambda: stream.read(1024*1024), b''):
        value.update(block)
        if outgoing is not None and not cloned:
            outgoing.write(block)
    after = os.fstat(incoming.fileno())
    identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if identity(before) != identity(after) or value.hexdigest() != expected['sha256']:
        raise ValueError('produced file changed during freeze: '+expected['path'])


def prior_delivery_files(parent):
    """Use the newest independently frozen manifest as a sharing hint."""
    for directory in sorted((p for p in parent.iterdir() if re.fullmatch('[a-f0-9]{64}',p.name)
                             and p.is_dir() and not p.is_symlink()), key=lambda p:p.stat().st_mtime_ns, reverse=True):
        try:
            with open_plain(directory,'manifest.json') as stream:
                raw = stream.read()
            if hashlib.sha256(raw).hexdigest() != directory.name:
                continue
            return {(row['sha256'],row['bytes']):(directory,row['path'])
                    for row in json.loads(raw)['files']}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return {}


def published_scene_files(project, binding):
    """Only immutable inputs of selected, published builds can back frozen exports."""
    if binding.get('projectId') != project.name:
        return
    for selected in binding.get('environmentRefs', [{'revision': binding.get('revision')}]):
        revision = selected['revision']
        try:
            if relative(revision).parts != (revision,):
                continue
            prefix = 'revisions/'+revision+'/'
            with open_plain(project,prefix+'manifest.json') as stream:
                raw = stream.read()
            build = json.loads(raw)
            ref = 'projects/'+project.name+'/'+prefix+'manifest.json'
            job = build['publicationJobId']
            if (relative(job).parts != (job,) or build['schema'] != 'sceneagent-build-v6'
                    or build['status'] != 'completed' or build['projectId'] != project.name
                    or build['revision'] != revision or build['artifacts']['manifest'] != ref):
                continue
            with open_plain(project.parent.parent,'jobs/'+job+'/status.json') as stream:
                status = json.load(stream)
            with open_plain(project.parent.parent,'jobs/'+job+'/result.json') as stream:
                receipt = json.load(stream)
            if (status['jobId'] != job or status['state'] != 'completed'
                    or receipt['projectId'] != project.name or receipt['revision'] != revision
                    or receipt['publicationArtifactDigests'][ref] != hashlib.sha256(raw).hexdigest()):
                continue
            for name, sha in {**build['assets'], **build['frozenArtifactDigests']}.items():
                if name.startswith(('dependencies/', 'visuals/')) or name in ('scene-source.usda','preview.glb','preview-raw.glb'):
                    yield sha, (project, prefix+name)
        except (OSError, ValueError, KeyError, TypeError):
            continue  # An unavailable sharing hint must not block a verified independent copy.


def link_verified_delivery_file(candidate, target, row, mode, incoming):
    if candidate is None:
        return False
    try:
        old = plain(*candidate)
        info = old.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size != row['bytes'] or stat.S_IMODE(info.st_mode) != mode
                or os.path.samestat(info,os.fstat(incoming.fileno()))):
            return False
        os.link(old,target,follow_symlinks=False)
    except (ValueError, FileNotFoundError):
        return False
    except OSError as error:
        if error.errno in (errno.EOPNOTSUPP, errno.EACCES, errno.EPERM, errno.EMLINK, errno.EXDEV):
            return False
        raise
    if not target.is_symlink() and digest(target) == row['sha256']:
        return True
    target.unlink()
    return False


def freeze(project, pointer, binding, episodes, *, staging=None, witnesses=None, journal=None):
    """Copy only a declared closure; large arrays and videos never enter host memory."""
    if not re.fullmatch('[a-f0-9]{64}', pointer.get('sha256', '')):
        raise ValueError('invalid produced manifest digest')
    name = relative(pointer['manifestRef'])
    if name.parts[:3] != ('projects', project.name, 'delivery') or name.name != 'manifest.json':
        raise ValueError('produced manifest must belong to this project delivery directory')
    source_prefix = Path(*name.parts[2:-1])
    with open_plain(project, str(source_prefix/'manifest.json')) as stream: data = stream.read()
    if hashlib.sha256(data).hexdigest() != pointer['sha256']:
        raise ValueError('produced manifest digest differs')
    destination = project/'deliveries/artifacts'/pointer['sha256']
    if destination.exists():
        manifest = verify(destination, pointer['sha256'], binding, episodes, project=project, witnesses=witnesses)
        return destination, manifest
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = staging or Path(tempfile.mkdtemp(prefix='.freeze-', dir=destination.parent))
    if staging is not None:
        temporary.mkdir(mode=0o700, exist_ok=True)
        if temporary.is_symlink(): raise ValueError('invalid receiver staging directory')
    try:
        manifest_path = plain(temporary,'manifest.json')
        if manifest_path.exists() and manifest_path.read_bytes() != data:
            manifest_path.unlink()
        if not manifest_path.exists():
            with manifest_path.open('xb') as stream: stream.write(data)
        manifest = _manifest(temporary, pointer['sha256'], binding, episodes)
        copies = {}
        previous = prior_delivery_files(destination.parent)
        scene_files = dict(published_scene_files(project, binding))
        frozen_mode = stat.S_IMODE((temporary/'manifest.json').stat().st_mode)
        def remember(row, target):
            if witnesses is None: return
            stamp = _file_stamp(target.lstat())
            if journal is not None and row['bytes'] >= 1024*1024 and witnesses.get(row['path']) != stamp:
                with open_plain(temporary,row['path']) as member:
                    os.fsync(member.fileno())
                    if _file_stamp(os.fstat(member.fileno())) != stamp:
                        raise ValueError('staged member changed: '+row['path'])
                journal.write((json.dumps([row['path'],stamp])+'\n').encode())
                journal.flush()
                os.fsync(journal.fileno())
            witnesses[row['path']] = stamp

        for row in manifest['files']:
            target = plain(temporary, row['path'])
            target.parent.mkdir(parents=True, exist_ok=True)
            key = (row['sha256'], row['bytes'])
            if staging is not None and target.exists():
                with open_plain(temporary,row['path']) as staged:
                    stamp = _file_stamp(os.fstat(staged.fileno()))
                    try:
                        if not witnesses or witnesses.get(row['path']) != stamp:
                            copy_verified_input(staged,None,row)
                    except ValueError:
                        target.unlink()
                    else:
                        copies.setdefault(key,target)
                        remember(row,target)
                        continue
            with open_plain(project, str(source_prefix/row['path'])) as incoming:
                if key in copies:
                    copy_verified_input(incoming, None, row)
                    try:
                        os.link(copies[key], target)
                    except OSError as error:
                        if error.errno not in (errno.EOPNOTSUPP, errno.EPERM, errno.EMLINK, errno.EXDEV):
                            raise
                        shutil.copyfile(copies[key], target)
                elif link_verified_delivery_file(previous.get(key) or scene_files.get(row['sha256']), target, row, frozen_mode, incoming):
                    copy_verified_input(incoming,None,row)
                else:
                    with target.open('x+b') as outgoing:
                        copy_verified_input(incoming, outgoing, row)
            copies.setdefault(key,target)
            remember(row,target)
        if staging is not None:
            declared = {row['path'] for row in manifest['files']} | {'manifest.json'}
            if any(p.is_symlink() or p.is_file() and p.relative_to(temporary).as_posix() not in declared
                   for p in temporary.rglob('*')):
                raise ValueError('unexpected receiver staging file')
        _generation_archives(temporary, manifest, project)
        try:
            temporary.rename(destination)
        except OSError as error:
            if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            if witnesses is not None: witnesses.clear()
            verify(destination, pointer['sha256'], binding, episodes, witnesses=witnesses)
            if staging is not None: shutil.rmtree(temporary)
        return destination, manifest
    finally:
        if staging is None and temporary.exists(): shutil.rmtree(temporary)


def validate_training_row(row, event_ids):
    """Check a training container, leaving target-model length and causal quality to its author/reviewer."""
    refs = row.get('sourceEventIds') if isinstance(row, dict) else None
    if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or ref not in event_ids for ref in refs):
        raise ValueError('training JSONL lacks real source events')
    tools = row.get('tools')
    if tools is not None:
        if not isinstance(tools, list): raise ValueError('training tools must be function declarations')
        for tool in tools:
            function = tool.get('function') if isinstance(tool, dict) else None
            if (not isinstance(function, dict) or tool.get('type', 'function') != 'function'
                    or not isinstance(function.get('name'), str) or not function['name']
                    or 'parameters' in function and not isinstance(function['parameters'], dict)):
                raise ValueError('invalid training function declaration')
    if 'messages' not in row:
        if not isinstance(row.get('prompt'), str) or not isinstance(row.get('completion'), str):
            raise ValueError('training JSONL requires messages or prompt/completion strings')
        return
    if not isinstance(row['messages'], list) or not row['messages']:
        raise ValueError('training messages must be a nonempty list')
    for message in row['messages']:
        if not isinstance(message, dict) or message.get('role') not in ('system', 'developer', 'user', 'assistant', 'tool'):
            raise ValueError('training message requires a supported role')
        calls = message.get('tool_calls')
        if calls is not None:
            if not isinstance(calls, list) or calls and message['role'] != 'assistant':
                raise ValueError('training tool_calls must be assistant function calls')
            for call in calls:
                function = call.get('function') if isinstance(call, dict) else None
                if (not isinstance(function, dict) or call.get('type', 'function') != 'function'
                        or not isinstance(function.get('name'), str) or not function['name']
                        or not isinstance(function.get('arguments'), (str, dict))):
                    raise ValueError('training tool call requires a function name and arguments')
        content = message.get('content')
        if content is None and calls: continue
        if isinstance(content, str): continue
        if not isinstance(content, list) or not content:
            raise ValueError('training message requires text or multimodal content')
        for part in content:
            if (not isinstance(part, dict) or not isinstance(part.get('type'), str) or not part['type']
                    or len(part) < 2 or part['type'] in ('text', 'input_text') and not isinstance(part.get('text'), str)):
                raise ValueError('invalid training content part')
            if part['type'] == 'image_url' and (not isinstance(part.get('image_url'), dict)
                    or not isinstance(part['image_url'].get('url'), str) or not part['image_url']['url']):
                raise ValueError('invalid training image URL content')


def _frame_selection(space, shape):
    import h5py
    import math
    if space.get_select_type() != h5py.h5s.SEL_HYPERSLABS or not space.is_regular_hyperslab():
        raise ValueError('HDF5 frame view requires a regular frame selection')
    lo, hi = space.get_select_bounds()
    if (len(lo) != 4 or lo[1:] != (0,0,0) or tuple(x+1 for x in hi[1:]) != shape[1:]
            or hi[0] >= shape[0]):
        raise ValueError('HDF5 frame selection outside complete image planes')
    start, stride, count, block = space.get_regular_hyperslab()
    if count[0] == 1 or block[0] == stride[0]:
        step = 1
    elif block[0] == 1:
        step = stride[0]
    else:
        raise ValueError('unsupported blocked virtual frame selection')
    positions = range(lo[0], hi[0]+1, step)
    if space.get_select_npoints() != len(positions)*math.prod(shape[1:]):
        raise ValueError('HDF5 frame selection has holes')
    return positions


def _physical_frames(hdf, mapping, view):
    import h5py
    if mapping.file_name != '.' or '%' in mapping.dset_name or not mapping.dset_name.startswith('/'):
        raise ValueError('HDF5 frame view requires a same-file source')
    target = hdf
    for part in mapping.dset_name[1:].split('/'):
        if not isinstance(target, h5py.Group) or not isinstance(target.get(part, getlink=True), h5py.HardLink):
            raise ValueError('HDF5 frame source must be a physical internal dataset')
        target = target[part]
    if (not isinstance(target,h5py.Dataset) or target.is_virtual or target.external
            or target.dtype != view.dtype or target.shape[1:] != view.shape[1:]):
        raise ValueError('HDF5 frame source differs from the declared pixels')
    return target


def _validate_frame_view(hdf, view):
    import h5py
    import numpy as np
    parts = view.name.split('/')
    if (len(parts)!=5 or parts[1]!='data' or parts[3] not in ('obs','next_obs')
            or view.ndim!=4 or not all(view.shape) or view.dtype.name!='uint8' or view.shape[-1]!=3):
        raise ValueError('invalid HDF5 episode RGB view')
    demo, key, offset = hdf['/data/'+parts[2]], parts[4], int(parts[3]=='next_obs')
    if 'frame_sources' in demo and not isinstance(demo['frame_sources'],h5py.Group):
        raise ValueError('frame_sources must be a physical HDF5 group')
    compact = 'frame_sources' in demo and key in demo['frame_sources']
    maps = view.virtual_sources()
    period = len(maps)
    n = len(view)
    if not 1 <= period <= n or not compact and period != 1:
        raise ValueError('invalid number of frame selections')
    if compact:
        if not isinstance(demo.get('frame_indices'),h5py.Group):
            raise ValueError('missing source-frame index group')
        indices = demo['frame_indices'][key]
        if not isinstance(indices,h5py.Dataset) or indices.shape != (n+1,) or indices.dtype.kind not in 'iu' or indices.is_virtual or indices.external:
            raise ValueError('invalid physical source-frame indices')
    seen = set()
    for mapping in maps:
        target = _physical_frames(hdf, mapping, view)
        v = _frame_selection(mapping.vspace,view.shape)
        s = _frame_selection(mapping.src_space,target.shape)
        if (v.start in seen or v.start >= period or v != range(v.start,n,period)
                or s.step != 1 or len(v) != len(s)):
            raise ValueError('frame views require complete non-overlapping clock phases')
        seen.add(v.start)
        if compact:
            if target.id != demo['frame_sources'][key].id:
                raise ValueError('frame view references another pixel source')
            for pos in range(0,len(v),4096):
                size = min(4096,len(v)-pos)
                first = offset+v[pos]
                values = indices[first:first+period*size:period]
                if not np.array_equal(values,np.arange(s[pos],s[pos]+size)):
                    raise ValueError('frame mapping differs from the source-frame indices')
        elif s.start != offset or len(target) != n+1:
            raise ValueError('HDF5 view differs from the contiguous observation boundary')
    return parts, target


def validate_hdf_storage(hdf):
    """Validate internal RGB views before allowing training libraries to read pixels."""
    import h5py
    seen = set()
    pairs, soft_links, views = {}, [], []
    def walk(group):
        if group.id in seen:
            return
        seen.add(group.id)
        for key in group:
            link = group.get(key, getlink=True)
            if isinstance(link, h5py.ExternalLink):
                raise ValueError('HDF5 delivery requires internal datasets')
            if isinstance(link, h5py.SoftLink):
                soft_links.append((group,key))
                continue
            child = group[key]
            if child.file.id != hdf.id:
                raise ValueError('HDF5 link leaves this file')
            if isinstance(child, h5py.Group):
                walk(child)
            elif child.external:
                raise ValueError('HDF5 external storage is outside the declared closure')
            elif child.is_virtual:
                views.append(child)
    walk(hdf)
    # Resolve aliases only after every reachable hard-linked group has been checked.
    for group, key in soft_links:
        obj = group.get(key)
        if obj is None or obj.file.id != hdf.id:
            raise ValueError('HDF5 soft link does not resolve inside the file')
    for child in views:
        parts, target = _validate_frame_view(hdf, child)
        pairs.setdefault((parts[2],parts[4]), {})[parts[3]] = target.id
    if any(set(sides) != {'obs','next_obs'} or sides['obs'] != sides['next_obs'] for sides in pairs.values()):
        raise ValueError('HDF5 boundary views must share one real frame sequence')
    return bool(pairs)


def _check_frame_sources(project, row, demo, declarations, window_tools):
    """Bind training pixels and clock phases to the selected native episode."""
    import io
    import numpy as np
    from PIL import Image
    episode_id = row['episodeId']
    if project is None or relative(episode_id).parts != (episode_id,):
        raise ValueError('source-frame verification requires its original episode')
    episode = project/'episodes'/episode_id
    with open_plain(project, 'episodes/'+episode_id+'/manifest.json') as stream:
        data = stream.read()
    src = json.loads(data)
    manifest_ref = 'projects/'+project.name+'/episodes/'+episode_id+'/manifest.json'
    if (src.get('projectId') != project.name or src.get('episodeId') != episode_id
            or src.get('taskId') != row['taskId'] or src.get('revision') != row.get('revision')
            or src['artifacts']['manifest'] != manifest_ref or src.get('controlCycles') != row['steps']):
        raise ValueError('source-frame episode identity or cycle count differs')
    job = src['publicationJobId']
    if relative(job).parts != (job,):
        raise ValueError('invalid source publication job')
    for name in ('status','result'):
        with open_plain(project.parent.parent,'jobs/'+job+'/'+name+'.json') as stream:
            receipt = json.load(stream)
        if name == 'status' and (receipt.get('state')!='completed' or receipt.get('jobId')!=job):
            raise ValueError('source-frame episode is not published')
        if name == 'result' and receipt.get('publicationArtifactDigests',{}).get(manifest_ref)!=hashlib.sha256(data).hexdigest():
            raise ValueError('source-frame episode manifest differs from published bytes')

    n = row['steps']
    previous, ordinal, clocks = {}, {}, {}
    for key in demo['frame_sources']:
        spec = declarations[key]
        if (not isinstance(spec,dict) or not isinstance(spec.get('cameraId'),str)
                or not isinstance(spec.get('clockKey'),str) or '/' in spec['clockKey']):
            raise ValueError('invalid camera or clock declaration')
        for side in ('obs','next_obs'):
            clock = demo[side][spec['clockKey']]
            if clock.shape != (n,3) or clock.dtype.kind not in 'iu' or clock.is_virtual or clock.external:
                raise ValueError('source clock must store three native integer ticks per sample')
            clocks[key,side] = clock
        ordinal[key] = -1
    raw = hashlib.sha256()
    with open_plain(episode,'transitions.jsonl') as stream:
        for i in range(n):
            line = stream.readline();raw.update(line)
            cycle = json.loads(line)
            if cycle['cycleId'] != i:
                raise ValueError('source control cycle differs from training row')
            if i % 256 == 0:
                chunk = {k:v[i:i+256] for k,v in clocks.items()}
                indices = {k:demo['frame_indices'][k][i:i+257] for k in ordinal}
            for offset,(side,boundary) in enumerate((('obs','observation'),('next_obs','nextObservation'))):
                state = cycle[boundary]
                for key in ordinal:
                    cam = declarations[key]['cameraId']
                    frame = state['cameraFrames'][cam]
                    identity = (frame['frameIndex'],frame['physicsStep'],frame['sha256'])
                    expected = (state['physicsStep'],*identity[:2])
                    if (frame['cameraId'] != cam or tuple(chunk[key,side][i%256]) != expected
                            or frame['path'] != f"frames/{cam}/{identity[0]:06d}.png"):
                        raise ValueError('training clock differs from the authorized source frame')
                    if previous.get(key) != identity:
                        if key in previous and (offset==0 or identity[0] <= previous[key][0] or identity[1] <= previous[key][1]):
                            raise ValueError('source frame discontinuity at observation boundary')
                        ordinal[key] += 1
                        with open_plain(episode,frame['path']) as picture:
                            encoded = picture.read()
                        if hashlib.sha256(encoded).hexdigest() != identity[2]:
                            raise ValueError('recorded image differs from its digest')
                        with Image.open(io.BytesIO(encoded)) as image:
                            if not np.array_equal(np.asarray(image.convert('RGB')),demo['frame_sources'][key][ordinal[key]]):
                                raise ValueError('physical training pixels differ from the real source frame')
                        previous[key] = identity
                    if int(indices[key][i%256+offset]) != ordinal[key]:
                        raise ValueError('training window index differs from the real frame clock')
        if stream.read(1) or raw.hexdigest() != src['artifactDigests']['transitions']:
            raise ValueError('source transitions differ from the published episode')
    for key,last in ordinal.items():
        if last+1 != len(demo['frame_sources'][key]):
            raise ValueError('unused or missing source frames')
        for start in {0,max(0,n-8)}:
            stop = min(start+8,n)
            before,after = window_tools.read_frame_window(demo,key,start,stop)
            if not np.array_equal(before,demo['obs'][key][start:stop]) or not np.array_equal(after,demo['next_obs'][key][start:stop]):
                raise ValueError('training window differs from its standard HDF5 views')


def read_formats(directory, manifest, evaluator_source, *, project=None, window_tools=None, window_digest=None):
    """Official readers consume local bytes; producer self-reported passes are ignored."""
    from importlib.metadata import version

    outputs = required_outputs(manifest['binding']); products = manifest['products']
    checks = dict(libraries={})

    names = {row['path'] for row in manifest['files']}
    def file(name):
        if str(relative(name)) not in names:
            raise ValueError('required format entry is absent from closure: '+str(name))
        return plain(directory, name)
    def tree(name):
        relative(name)
        if not any(n.startswith(name+'/') for n in names):
            raise ValueError('required format directory is absent from closure: '+name)
        return plain(directory, name)

    if 'generation' in outputs:
        from harbor.models.trajectories import Trajectory

        generated = products['generation']
        event_ids = set(); current_generation = False
        with file(generated['rawTrace']).open() as stream:
            for line in stream:
                row = json.loads(line)
                if row.get('eventId'): event_ids.add(row['eventId'])
                current_generation |= row.get('generationId') == manifest['binding']['generationId']
        if not current_generation:
            raise ValueError('raw trace does not include this generation')
        atif_path = file(generated['atif'])
        trajectory = Trajectory.model_validate_json(atif_path.read_bytes())
        if trajectory.schema_version != 'ATIF-v1.7' or not trajectory.steps:
            raise ValueError('expected a nonempty pinned ATIF-v1.7 trajectory')
        def media_closure(value):
            if isinstance(value, list):
                for item in value: media_closure(item)
            elif isinstance(value, dict):
                if value.get('type') == 'image' and isinstance(value.get('source'), dict):
                    image = (atif_path.parent/value['source']['path']).resolve()
                    if not image.is_relative_to(directory): raise ValueError('ATIF image is outside frozen closure')
                    file(image.relative_to(directory).as_posix())
                for item in value.values(): media_closure(item)
        media_closure(trajectory.model_dump())
        training_rows = 0
        with file(generated['training']).open() as stream:
            for line in stream:
                row = json.loads(line)
                validate_training_row(row, event_ids)
                training_rows += 1
        if not training_rows: raise ValueError('empty training JSONL')

        checks['libraries']['harbor'] = version('harbor')
        checks['generation'] = dict(atifSteps=len(trajectory.steps), trainingRows=training_rows,
                                    archiveClosure=_generation_archives(directory, manifest))

    if 'demonstrations' in outputs and manifest['binding'].get('videoOnly'):
        groups = products.get('robot'); seen = set(); reports = []
        selected = {row['episodeId']: row for row in manifest['episodes']}
        if not project or not selected or len(selected) != len(manifest['episodes']) or not isinstance(groups, list) or not groups:
            raise ValueError('video delivery lacks its selected source episodes')
        for group in groups:
            if set(group) != {'video', 'mapping'}: raise ValueError('video delivery requires video and source mapping only')
            mapping = json.loads(file(group['mapping']).read_text()); rows = mapping.get('episodes')
            if not isinstance(rows, list) or len(rows) != 1: raise ValueError('each full video must bind one source episode')
            row = rows[0]; episode_id = row.get('episodeId')
            if episode_id not in selected or episode_id in seen or any(row.get(k) != v for k, v in selected[episode_id].items()):
                raise ValueError('video source selection differs')
            source = row.get('sourceVideo'); prefix = 'episodes/'+episode_id+'/'
            if not isinstance(source, str) or not source.startswith(prefix): raise ValueError('video must come from its selected episode')
            video = file(group['video'])
            if digest(video) != digest(plain(project, source)): raise ValueError('full source video bytes differ')
            result = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-count_frames',
                '-show_entries', 'stream=width,height,nb_read_frames', '-of', 'json', str(video)],
                capture_output=True, text=True, check=True, timeout=600)
            streams = json.loads(result.stdout).get('streams', [])
            if len(streams) != 1 or int(streams[0].get('nb_read_frames', 0)) < 2 or min(streams[0]['width'], streams[0]['height']) <= 0:
                raise ValueError('full video has no decodable motion frames')
            subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(video), '-map', '0:v:0', '-f', 'null', '-'],
                capture_output=True, check=True, timeout=600)
            seen.add(episode_id); reports.append(dict(episodeId=episode_id, frames=int(streams[0]['nb_read_frames']), sourceBytesMatch=True))
        if seen != set(selected): raise ValueError('selected episodes lack full videos')
        checks['robot'] = reports

    if 'demonstrations' in outputs and not manifest['binding'].get('videoOnly'):
        from lerobot.datasets.lerobot_dataset import LeRobotDataset
        import h5py
        import numpy as np
        import robomimic.utils.obs_utils as ObsUtils
        from robomimic.utils.dataset import SequenceDataset

        scoped = 'environmentRefs' in manifest['binding']
        def identity(row): return (row.get('revision'), row['episodeId']) if scoped else row['episodeId']
        selected = {identity(row) for row in manifest['episodes']}; seen = set(); groups = []
        revisions = {row['revision'] for row in manifest['binding'].get('environmentRefs', [])}
        if (not selected or len(selected) != len(manifest['episodes'])
                or scoped and any(row.get('revision') not in revisions for row in manifest['episodes'])):
            raise ValueError('robot training groups do not match selected source episodes')
        if not isinstance(products.get('robot'), list) or not products['robot']:
            raise ValueError('both robot training formats are required')
        for group in products['robot']:
            mapping = json.loads(file(group['mapping']).read_text())
            rows = mapping['episodes']; ids = [row['episodeId'] for row in rows]; identities = [identity(row) for row in rows]
            if (not rows or len(identities) != len(set(identities)) or seen.intersection(identities)
                    or not set(identities).issubset(selected)
                    or {row['lerobotEpisodeIndex'] for row in rows} != set(range(len(rows)))
                    or len({row['hdf5Demo'] for row in rows}) != len(rows)):
                raise ValueError('robot training groups do not match selected source episodes')
            seen.update(identities)
            dataset_root = tree(group['lerobot'])
            info = json.loads(file(group['lerobot']+'/meta/info.json').read_text())
            for key in ('data_path', 'video_path'):
                if info.get(key): relative(info[key])
            data = LeRobotDataset('local/delivery', root=dataset_root, download_videos=False, video_backend='pyav')
            if data.num_episodes != len(rows) or len(data) != sum(row['steps'] for row in rows):
                raise ValueError('LeRobot episode or step count differs from the source mapping')
            hdf5_path = file(group['hdf5'])
            with h5py.File(hdf5_path, 'r') as hdf:
                has_frame_views = validate_hdf_storage(hdf)
                if set(hdf['data']) != {row['hdf5Demo'] for row in rows}:
                    raise ValueError('HDF5 episodes differ from source mapping')
                for row in rows:
                    demo = hdf['data'][row['hdf5Demo']]
                    if (type(row['steps']) is not int or row['steps'] <= 0
                            or len(demo['actions']) != row['steps'] or demo.attrs['num_samples'] != row['steps']
                            or set(demo['obs']) != set(mapping['hdf5Obs'])):
                        raise ValueError('HDF5 sample or observation mapping differs')
                    if 'frame_sources' in demo:
                        keys = set(demo['frame_sources'])
                        specs = mapping.get('compactCameras', {})
                        if (not keys or keys != set(demo['frame_indices']) or not keys.issubset(specs)
                                or any(mapping['hdf5Obs'].get(k) != 'rgb' or not demo['obs'][k].is_virtual
                                       or not demo['next_obs'][k].is_virtual for k in keys)):
                            raise ValueError('compact RGB sources lack paired views and camera mappings')
                        if window_tools is None:
                            if __package__:
                                from . import read_frame_window as window_tools
                            else:
                                import read_frame_window as window_tools
                            window_digest = digest(Path(window_tools.__file__))
                        if digest(file(group['frameWindowReader'])) != window_digest:
                            raise ValueError('packaged training window reader differs from the qualified reader')
                        _check_frame_sources(project,row,demo,specs,window_tools)
                    if not np.isfinite(demo['actions'][0]).all():
                        raise ValueError('HDF5 action sample is nonfinite')
            specs = {}
            for key, modality in mapping['hdf5Obs'].items(): specs.setdefault(modality, []).append(key)
            ObsUtils.initialize_obs_utils_with_obs_specs({'obs': specs})
            sequence = SequenceDataset(hdf5_path=str(hdf5_path), obs_keys=list(mapping['hdf5Obs']),
                action_keys=('actions',), action_config={'actions': {'normalization': None}},
                dataset_keys=(), load_next_obs=has_frame_views, hdf5_cache_mode=None,
                hdf5_normalize_obs=False, hdf5_use_swmr=False, frame_stack=1, seq_length=1,
                pad_frame_stack=True, pad_seq_length=True)
            try:
                for row in rows:
                    index = row['lerobotEpisodeIndex']
                    if type(index) is not int or not 0 <= index < data.num_episodes:
                        raise ValueError('invalid LeRobot episode mapping')
                    start = int(data.meta.episodes[index]['dataset_from_index'])
                    for at in (start, start+row['steps']-1):
                        sample = data[at]
                        if int(sample['episode_index']) != index or not np.isfinite(sample['action'].numpy()).all():
                            raise ValueError('LeRobot mapped sample is invalid')
                if not len(sequence) or not np.isfinite(sequence[0]['actions']).all():
                    raise ValueError('HDF5 SequenceDataset sample is invalid')
            finally:
                sequence.close_and_delete_hdf5_handle()
            groups.append(dict(episodes=ids, samples=len(data), readers=['LeRobotDataset', 'robomimic.SequenceDataset'],
                               **({'sourceFrameVerification':True} if mapping.get('compactCameras') else {})))
        if seen != selected: raise ValueError('selected episodes lack both robot formats')

        checks['libraries'].update({name: version(name) for name in ('lerobot', 'h5py')})
        checks['robomimicReaderSha256'] = digest(Path(__import__('inspect').getfile(SequenceDataset)))
        checks['robot'] = groups

    if 'evaluation' in outputs:
        environment = products['environment']
        environment_root = tree(environment['root'])
        for key in ('readme', 'runtime'): file(environment[key])
        if file(environment['entrypoint']).read_bytes() != evaluator_source.encode():
            raise ValueError('environment entry must be the preserved standard evaluate.py')
        for reference in manifest['binding'].get('environmentRefs', [dict(revision=manifest['binding']['revision'])]):
            build = environment_root/'projects'/manifest['binding']['projectId']/'revisions'/reference['revision']/'manifest.json'
            file(str(build.relative_to(directory)))
        checks['environment'] = dict(root=environment['root'], scope='closure_read; native_new_root_probe_required')
    return checks


def consume(project, pointer, binding, episodes, consumer_digest, evaluator_source, *, frozen_ref=None, window_tools=None, window_digest=None, compact=False, prepared=None):
    if not re.fullmatch('[0-9a-f]{64}', consumer_digest):
        raise ValueError('invalid format reader digest')
    if frozen_ref is None:
        directory, manifest = prepared or freeze(project, pointer, binding, episodes)
        # Some upstream readers print progress. Keep the transport reply a single JSON object.
        import contextlib
        import sys
        with contextlib.redirect_stdout(sys.stderr):
            checks = read_formats(directory, manifest, evaluator_source, project=project, window_tools=window_tools, window_digest=window_digest)
        report = dict(schema='sceneagent-produced-consumption-v1', passed=True, consumerDigest=consumer_digest,
                      binding=binding, episodes=episodes, checks=checks)
        report_name = 'read-'+consumer_digest+'.json'
        raw_report = json.dumps(report,ensure_ascii=False,allow_nan=False).encode()
        with tempfile.NamedTemporaryFile(dir=directory,delete=False) as temp:
            pending = Path(temp.name)
            try:
                temp.write(raw_report)
                temp.flush()
                os.replace(pending,directory/report_name)
            finally:
                pending.unlink(missing_ok=True)
    else:
        expected = Path('projects')/project.name/'deliveries/artifacts'/pointer['sha256']/'manifest.json'
        if relative(frozen_ref) != expected: raise ValueError('frozen produced manifest scope differs')
        directory = project/'deliveries/artifacts'/pointer['sha256']
        manifest = verify(directory, pointer['sha256'], binding, episodes)
        report_name = 'read-'+consumer_digest+'.json'
        raw_report = plain(directory, report_name).read_bytes()
        report = json.loads(raw_report)
        if (report.get('consumerDigest') != consumer_digest or report.get('binding') != binding
                or report.get('episodes') != episodes or report.get('passed') is not True):
            raise ValueError('frozen format consumption report differs')
    prefix = directory.relative_to(project.parent.parent).as_posix()
    def references(value):
        if isinstance(value, dict): return {key: references(item) for key, item in value.items()}
        if isinstance(value, list): return [references(item) for item in value]
        return prefix+'/'+str(relative(value))
    outputs = required_outputs(binding)
    products = {key: manifest['products'][key] for output, key in (('generation', 'generation'),
        ('demonstrations', 'robot'), ('evaluation', 'environment')) if output in outputs}
    if compact:
        report = {k:v for k,v in report.items() if k != 'checks'}
        file_info = {'fileCount': len(manifest['files']), 'totalBytes': sum(row['bytes'] for row in manifest['files']),
                     'reportSha256': hashlib.sha256(raw_report).hexdigest()}
    else:
        file_info = {'files': [dict(artifactRef=prefix+'/'+row['path'], bytes=row['bytes'], sha256=row['sha256'])
                               for row in manifest['files']]}
    return {**report, **pointer, 'frozenManifestRef': prefix+'/manifest.json',
            **({'environmentRoot': prefix+'/'+products['environment']['root']} if 'evaluation' in outputs else {}),
            'products': references(products), 'artifactRef': prefix+'/'+report_name,
            **file_info}


def _receiver_save(path, value):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


def _reader_environment():
    from importlib.metadata import Distribution
    # Search installed directories separately from wheels. importlib's cached ZIP
    # handles must not share a file offset between a polling parent and its reader.
    directories = [entry for entry in sys.path if Path(entry).is_dir()]
    versions = {}
    for name in ('harbor','pydantic','h5py','numpy','pillow','lerobot','robomimic','torch','datasets','av'):
        dist = next(iter(Distribution.discover(name=name,path=directories)),None)
        versions[name] = dist.version if dist else None
    for entry in map(Path,sys.path):
        if entry.suffix == '.whl' and entry.is_file():
            versions[entry.name] = digest(entry)
        dataset = entry/'robomimic/utils/dataset.py'
        if dataset.is_file() and 'robomimic_reader_sha256' not in versions:
            versions['robomimic_reader_sha256'] = digest(dataset)
    return versions


def _resume_freeze(base, project, pointer, binding, episodes):
    sha = pointer['sha256']
    checkpoint = base/'frozen-files.json'
    witnesses = json.loads(checkpoint.read_bytes()) if checkpoint.is_file() else {}
    progress = base/'partial-files.jsonl'
    with progress.open('a+b') as journal:
        journal.seek(0)
        for line in journal:
            if not line.endswith(b'\n'):
                journal.truncate(journal.seek(0,os.SEEK_END)-len(line))
                break
            name, stamp = json.loads(line)
            witnesses[name] = stamp
        staging = project/'deliveries/artifacts'/('.freeze-'+sha)
        prepared = freeze(project,pointer,binding,episodes,staging=staging,witnesses=witnesses,journal=journal)
    _receiver_save(checkpoint,witnesses)
    progress.unlink(missing_ok=True)
    return prepared


def prepare_receiver(project, pointer, binding, episodes, consumer_digest, evaluator_source, *,
                     job_id, window_tools=None, window_digest=None, compact=True, detach=False, seconds=600, cancel=False, frozen_ref=None):
    """Attach by package digest. A kernel-owned lease spans copying and format verification."""
    import fcntl
    import signal
    sha = pointer.get('sha256','')
    if (not re.fullmatch('[a-f0-9]{64}',sha) or not re.fullmatch('[a-zA-Z0-9_-]{1,128}',job_id)
            or binding.get('projectId') != project.name):
        raise ValueError('invalid delivery preparation identity')
    base = project.parent.parent/'delivery-preparations'/project.name/sha
    base.mkdir(mode=0o700,parents=True,exist_ok=True)
    cancellation = base/(job_id+'-cancel.json')
    if cancel:
        _receiver_save(cancellation,dict(jobId=job_id,sha256=sha))
        return {'cancelRequested':True}
    if cancellation.exists(): raise ValueError('delivery preparation cancelled')
    name = relative(pointer['manifestRef'])
    if name.parts[:3] != ('projects',project.name,'delivery') or name.name != 'manifest.json':
        raise ValueError('invalid delivery manifest path')
    # Short polls need no producer bytes. Both sources are bound before returning success.
    with (base/'receiver.lock').open('a+b') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            try: owner = json.loads((base/'active.json').read_bytes())
            except FileNotFoundError: owner = {}
            return {'receiverPending':True,'sha256':sha,'receiver':owner}
        if frozen_ref is not None:
            _receiver_save(base/'active.json',dict(jobId=job_id,pid=os.getpid(),sha256=sha,phase='terminal'))
            try:
                return consume(project,pointer,binding,episodes,consumer_digest,evaluator_source,
                               frozen_ref=frozen_ref,window_tools=window_tools,window_digest=window_digest,compact=compact)
            finally:
                (base/'active.json').unlink(missing_ok=True)
        implementation = [consumer_digest,hashlib.sha256(evaluator_source.encode()).hexdigest(),window_digest,
                          sys.executable,sys.version,_reader_environment()]
        reader_digest = hashlib.sha256(json.dumps(implementation,sort_keys=True).encode()).hexdigest()
        identity = [reader_digest,binding,episodes,compact]
        key = hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        completed = base/(key+'.json')
        state = base/(job_id+'-'+key+'.json')
        frozen = project/'deliveries/artifacts'/sha
        last = json.loads(state.read_bytes()) if state.is_file() else {}
        if last.get('state') == 'failed': raise ValueError(last['error'])
        if last.get('state') == 'completed' and completed.is_file() and (frozen/('read-'+reader_digest+'.json')).is_file():
            cached = json.loads(completed.read_bytes())
            with open_plain(project,Path(*name.parts[2:]).as_posix()) as stream:
                if hashlib.sha256(stream.read()).hexdigest()!=sha: raise ValueError('producer manifest changed')
            with open_plain(frozen,'read-'+reader_digest+'.json') as stream:
                if hashlib.sha256(stream.read()).hexdigest() != cached['reportSha256']:
                    raise ValueError('prepared format report changed')
            return {**cached['result'],**pointer}
        child = False
        if detach:
            pid = os.fork()
            if pid: return {'receiverPending':True,'sha256':sha}
            child = True
        try:
            if child:
                os.setsid()
                with open(os.devnull,'rb') as no_input, (base/(job_id+'.log')).open('ab') as log:
                    os.dup2(no_input.fileno(),0); os.dup2(log.fileno(),1); os.dup2(log.fileno(),2)
                import time
                deadline = time.monotonic()+seconds
                def check_budget(*unused):
                    if cancellation.exists(): raise InterruptedError('delivery preparation cancelled')
                    if time.monotonic() >= deadline:
                        raise TimeoutError('delivery preparation exceeded its requested execution budget')
                signal.signal(signal.SIGALRM,check_budget)
                signal.setitimer(signal.ITIMER_REAL,1,1)
            owner = dict(jobId=job_id,pid=os.getpid(),sha256=sha,phase='freezing')
            _receiver_save(base/'active.json',owner)
            _receiver_save(state,dict(state='running',**owner))
            prepared = _resume_freeze(base,project,pointer,binding,episodes)
            owner['phase'] = 'reading_formats'
            _receiver_save(base/'active.json',owner)
            cached = json.loads(completed.read_bytes()) if completed.is_file() else None
            if cached and cached['reusable'] and (frozen/('read-'+reader_digest+'.json')).is_file():
                with open_plain(frozen,'read-'+reader_digest+'.json') as stream:
                    if hashlib.sha256(stream.read()).hexdigest()!=cached['reportSha256']:
                        raise ValueError('prepared format report changed')
                result = {**cached['result'],**pointer}
            else:
                result = consume(project,pointer,binding,episodes,reader_digest,evaluator_source,prepared=prepared,
                                 window_tools=window_tools,window_digest=window_digest,compact=compact)
                with open_plain(frozen,'read-'+reader_digest+'.json') as stream:
                    raw = stream.read()
                # These formats also check original episode media. Recheck on a different request.
                checks = json.loads(raw)['checks']
                groups = checks.get('robot',[])
                reusable = not binding.get('videoOnly') and not any(g.get('sourceFrameVerification') for g in groups)
                _receiver_save(completed,dict(result=result,reportSha256=hashlib.sha256(raw).hexdigest(),reusable=reusable))
            _receiver_save(state,dict(state='completed',jobId=job_id,sha256=sha))
            if not child: return result
        except BaseException as exc:
            if child: signal.setitimer(signal.ITIMER_REAL,0)
            _receiver_save(state,dict(state='failed',jobId=job_id,sha256=sha,error=str(exc)))
            if not child: raise
        finally:
            if child: signal.setitimer(signal.ITIMER_REAL,0)
            try: (base/'active.json').unlink(missing_ok=True)
            finally:
                if child: os._exit(0)
