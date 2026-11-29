"""Synchronize one generator-owned delivery directory to a private, resumable remote stage."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys


def identifier(name):
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,159}', name):
        raise ValueError('invalid project or delivery directory name')
    return name


def plain(root, name):
    p = root / name
    if not name or Path(name).is_absolute() or '..' in Path(name).parts or Path(name).as_posix() != name or p.resolve() != p:
        raise ValueError('invalid delivery path')
    return p


def checksum(stream, size):
    h = hashlib.sha256()
    while size:
        block = stream.read(min(size, 1024*1024))
        if not block:
            raise EOFError('short file')
        h.update(block)
        size -= len(block)
    return h.hexdigest()


def manifest(directory, draft_cache=None):
    rows = []
    for path in sorted(directory.rglob('*')):
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise ValueError('delivery staging accepts ordinary files')
        if draft_cache is not None:
            rows.append(path.relative_to(directory).as_posix())
            continue
        with path.open('rb') as stream:
            before = os.fstat(stream.fileno())
            sha = checksum(stream,before.st_size)
            after = path.lstat()
            if (before.st_dev,before.st_ino,before.st_size,before.st_ctime_ns) != (after.st_dev,after.st_ino,after.st_size,after.st_ctime_ns):
                raise ValueError('file changed while computing the delivery manifest')
            rows.append([path.relative_to(directory).as_posix(), before.st_size, sha, before.st_mode & 0o777])
    if draft_cache is not None:
        from examples.export_inputs import manifest_files
        files = manifest_files(directory, rows, draft_cache, include_mode=True)
        return [[f['path'], f['bytes'], f['sha256'], f['mode']] for f in files]
    return rows


def message(out, value):
    out.write(json.dumps(value, separators=(',', ':')).encode()+b'\n')
    out.flush()


def receive():
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    root, project, version, basis, rows = json.loads(inp.readline())
    project_dir = plain(Path(root).resolve(), 'projects/'+identifier(project))
    if not project_dir.is_dir():
        raise ValueError('unknown project')
    delivery = plain(project_dir, 'delivery')
    delivery.mkdir(exist_ok=True)
    dest = plain(delivery, identifier(version))
    old = plain(delivery, identifier(basis)) if basis else None
    if old and not old.is_dir():
        raise ValueError('missing delivery basis')
    names = set()
    for name,size,sha,mode in rows:
        if (not name or name in names or type(size) is not int or size < 0
                or not re.fullmatch('[a-f0-9]{64}',sha) or type(mode) is not int or not 0 <= mode <= 0o777):
            raise ValueError('invalid file manifest')
        names.add(name)
    identity = hashlib.sha256(json.dumps(rows, separators=(',', ':')).encode()).hexdigest()
    stage = plain(delivery, '.upload-'+identity+'-'+version)
    with plain(delivery, '.stage-'+version+'.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if dest.exists():
            if manifest(dest) != rows:
                raise ValueError('destination already exists with different content')
            message(out, {'complete':True, 'files':len(rows), 'sentBytes':0})
            return
        stage.mkdir(mode=0o700, exist_ok=True)
        plan = []
        for name, size, _, _ in rows:
            target = plain(stage, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() and old:
                base = plain(old, name)
                if base.is_file() and base.stat().st_size <= size:
                    shutil.copyfile(base, target)
            length = target.stat().st_size if target.is_file() else 0
            if 0 < length <= size:
                with target.open('rb') as stream:
                    plan.append([length, checksum(stream,length)])
            else:
                plan.append([0,None])
        message(out, {'prefixes':plan})
        accepted = json.loads(inp.readline())
        if len(accepted) != len(rows):
            raise ValueError('incomplete transfer plan')
        sent = 0
        for (name,size,_,mode), (available,_), offset in zip(rows,plan,accepted):
            if type(offset) is not int or offset not in (0,available) or not 0 <= offset <= size:
                raise ValueError('invalid resume boundary')
            target = plain(stage, name)
            if target.exists():
                target.chmod(0o600)
            with target.open('ab' if offset else 'wb') as stream:
                if stream.tell() != offset:
                    raise ValueError('resume file changed')
                remaining = size-offset
                while remaining:
                    chunk = inp.read(min(remaining,1024*1024))
                    if not chunk:
                        raise EOFError('interrupted transfer')
                    stream.write(chunk)
                    remaining -= len(chunk)
                    sent += len(chunk)
            target.chmod(mode)
        if manifest(stage) != rows:
            raise ValueError('delivery checksum, mode or file set changed')
        stage.rename(dest)
        message(out, {'complete':True, 'files':len(rows), 'sentBytes':sent})


def send(source, request, command):
    rows = manifest(source, source.parent/'.stage-manifest-witness.json')
    with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as child:
        try:
            message(child.stdin, [*request,rows])
            response = json.loads(child.stdout.readline())
            if not response.get('complete'):
                plans = response['prefixes']
                if len(plans) != len(rows):
                    raise ValueError('incomplete remote prefix list')
                offsets = []
                for (name,size,sha,_),(length,digest) in zip(rows,plans):
                    if type(length) is not int or not 0 <= length <= size:
                        raise ValueError('invalid prefix length')
                    with (source/name).open('rb') as stream:
                        matched = length and (sha if length == size else checksum(stream,length)) == digest
                    offsets.append(length if matched else 0)
                message(child.stdin, offsets)
                for (name,size,_,_),offset in zip(rows,offsets):
                    if size != offset:
                        with (source/name).open('rb') as stream:
                            stream.seek(offset)
                            remaining = size-offset
                            while remaining:
                                block = stream.read(min(remaining,1024*1024))
                                if not block:
                                    raise EOFError('delivery source truncated')
                                child.stdin.write(block)
                                remaining -= len(block)
                child.stdin.close()
                response = json.loads(child.stdout.readline())
            if child.wait() or response.get('complete') is not True:
                raise ValueError('delivery transfer did not finish')
            return response
        finally:
            child.stdin.close()


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    parser = argparse.ArgumentParser()
    parser.add_argument('project')
    parser.add_argument('version')
    parser.add_argument('--basis')
    parser.add_argument('--config', type=Path, default=Path(os.environ.get('SCENEAGENT_CONFIG') or Path(__file__).resolve().parents[1]/'studio.config.json'))
    args = parser.parse_args()
    config = json.loads(args.config.read_bytes())
    workspace = (args.config.resolve().parent/config.get('workspaceRoot',
        '.' if args.config.resolve()==Path(__file__).resolve().parents[1]/'studio.config.json' else 'workspace')).resolve()
    source = plain(workspace, 'projects/'+identifier(args.project)+'/delivery/'+identifier(args.version))
    if not source.is_dir():
        raise ValueError('missing local delivery directory')
    program = Path(__file__).read_text().split("if __name__ == '__main__':",1)[0]+'receive()'
    execute = [config['remotePython'],'-I','-B','-c',program]
    if config.get('runtimeMode', 'ssh' if config.get('remoteHost') else 'local') == 'ssh':
        execute = ['ssh','-C','-o','BatchMode=yes','-o','ConnectTimeout=12','-o','ServerAliveInterval=15',
                   '--',config['remoteHost'],shlex.join(execute)]
    print(json.dumps(send(source,[config['remoteRoot'],args.project,args.version,args.basis],execute)))
