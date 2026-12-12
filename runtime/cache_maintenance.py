"""Reclaim only private Kit derived data after the job reaches a durable terminal state."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time

# Studio submits j_* jobs. Direct frozen evaluators use worker.py's job_<uuid4 hex>.
JOB_NAME = re.compile(r'j_[A-Za-z0-9_-]+|job_[a-f0-9]{32}')

RECEIPTS = ('status.json', 'result.json', 'request.json', 'worker-request.json',
            'worker-parent.json', 'worker-process.json', 'performance.json', 'candidate.json','worker-exit.json','interface-caches.json')


def digest_file(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def plain_path(path, root):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('non-canonical path')
    path.relative_to(root)
    for part in [root, *path.parents]:
        if part == root or root in part.parents:
            if part.is_symlink():
                raise ValueError('symlink parent: ' + str(part))
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('symlink target: ' + str(path))
    return path


def receipt_digests(job):
    result = {}
    for name in RECEIPTS:
        path = job / name
        if path.is_symlink():
            raise ValueError('receipt is a symlink')
        if path.exists():
            if not path.is_file():
                raise ValueError('receipt is not a regular file')
            result[name] = digest_file(path)
    return result


def cache_fingerprint(path, device):
    h = hashlib.sha256()
    allocated = 0
    files = 0
    stack = [path]
    identity = None
    while stack:
        p = stack.pop()
        s = p.lstat()
        if s.st_dev != device or s.st_uid != os.getuid():
            raise ValueError('different device or owner in cache')
        if not (stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)):
            raise ValueError('symlink or special file in cache')
        if stat.S_ISREG(s.st_mode) and p.suffix not in {'', '.dat', '.lock'}:
            raise ValueError('unexpected derived-cache file type')
        if stat.S_ISREG(s.st_mode) and s.st_nlink != 1:
            raise ValueError('shared hardlink in cache')
        if identity is None:
            identity = [s.st_dev, s.st_ino]
        row = (str(p.relative_to(path)), s.st_dev, s.st_ino, s.st_mode,
               s.st_size, s.st_mtime_ns, s.st_blocks)
        h.update(repr(row).encode())
        allocated += s.st_blocks * 512
        if stat.S_ISDIR(s.st_mode):
            stack.extend(sorted(p.iterdir(), reverse=True))
        else:
            files += 1
    return {'identity': identity, 'digest': h.hexdigest(),
            'allocatedBytes': allocated, 'files': files}


def process_snapshot(root, extra_paths=()):
    live = {}
    blocked = set()
    unreadable = []
    unknown = []
    pattern = re.compile(re.escape(str(root / 'jobs') + '/') + r'([A-Za-z0-9_-]+)')
    def inspect_text(text):
        blocked.update(pattern.findall(text))
        for path in extra_paths:
            if str(path) in text:
                blocked.add(str(path))
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            fields = (proc / 'stat').read_text().split(') ', 1)[1].split()
            if fields[0] == 'Z':
                continue
            if int(proc.name) == os.getpid():
                continue  # The maintenance caller has finished the worker and its receipt.
            live[int(proc.name)] = fields[19]
            command = (proc / 'cmdline').read_bytes().decode(errors='replace')
            comm = (proc / 'comm').read_text().strip()
            inspect_text(command)
            inaccessible = []
            for sub in ('cwd', 'exe'):
                try:
                    inspect_text(os.readlink(proc / sub))
                except PermissionError:
                    inaccessible.append(sub)
                except FileNotFoundError:
                    pass
            try:
                for fd in (proc / 'fd').iterdir():
                    try:
                        inspect_text(os.readlink(fd))
                    except FileNotFoundError:
                        pass
            except PermissionError:
                inaccessible.append('fd')
            try:
                inspect_text((proc / 'maps').read_text())
            except PermissionError:
                inaccessible.append('maps')
            if inaccessible:
                record = {'pid': int(proc.name), 'comm': comm, 'fields': inaccessible}
                unreadable.append(record)
                # These privileged login/session services are not simulation workers.
                # Preserve this limitation; do not silently ignore unknown processes.
                if comm not in {'systemd', '(sd-pam)', 'sshd', 'sftp-server'}:
                    unknown.append(record)
        except (FileNotFoundError, ProcessLookupError):
            pass
        except PermissionError:
            unknown.append({'pid': int(proc.name), 'fields': ['identity']})
    if unknown:
        raise RuntimeError('uninspectable non-service processes: ' + json.dumps(unknown))
    return live, blocked, unreadable


class CacheBusy(ValueError):
    pass


def check_job(job, paths, live, blocked):
    state = json.loads((job / 'status.json').read_text())
    if state.get('jobId') != job.name or state.get('state') not in {'completed', 'failed', 'cancelled'}:
        raise ValueError('job is not terminal with matching identity')
    if job.name in blocked:
        raise CacheBusy('live process references this job')
    for name in ('status.json', 'worker-parent.json', 'worker-process.json'):
        p = job / name
        if not p.exists():
            continue
        value = json.loads(p.read_text())
        identities = dict(value.get('members') or {})
        if value.get('pid'):
            identities[str(value['pid'])] = value.get('processToken')
        for pid, token in identities.items():
            current = live.get(int(pid))
            if current is not None and (token is None or current == str(token)):
                raise CacheBusy('recorded worker or child process remains alive')
    result_path = job / 'result.json'
    if result_path.exists():
        result = json.loads(result_path.read_text())
        refs = result.get('publicationArtifactDigests', {})
        for ref in refs:
            for path in paths:
                for candidate in (str(path), str(path.relative_to(job.parent.parent))):
                    if ref == candidate or ref.startswith(candidate + '/'):
                        raise ValueError('published artifact references cache')
    return state['state']


@contextlib.contextmanager
def terminal_lock(job):
    fd = os.open(job / 'terminal.lock', os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)



def interface_cache_paths(job, result):
    """Derive exact SDK portable roots from this consumer's independently verified report."""
    from runtime.scene import valid_id
    root = job.parent.parent
    request = json.loads((job/'worker-request.json').read_bytes())
    if request['operation'] != 'consume' or request['jobId'] != job.name or request['projectId'] != result['projectId']:
        return [], []
    reports = root/'projects'/valid_id(request['projectId'])/'consumer-reports'
    output = reports/valid_id(request['requestId'])
    if root/result['artifactRef'] != output/'report.json':
        raise ValueError('consumer report outside its job')
    groups = result.get('runtimeGroups')
    sources, seals = [], []
    if groups is None:
        sources.append((result,output,job))
    else:
        for group in groups:
            ref = plain_path(root/group['artifactRef'],root)
            if ref.name != 'report.json' or ref.parent.parent != reports or not re.fullmatch('runtime_[a-f0-9]{64}',ref.parent.name):
                raise ValueError('unexpected child report scope')
            if digest_file(ref) != group['sha256']:
                raise ValueError('child report changed')
            child = output/'runtimes'/ref.parent.name
            seal = plain_path(child/'candidate.json',root)
            if group.get('candidateSha256') != digest_file(seal):
                raise ValueError('child candidate changed or unregistered')
            seals.append(seal)
            sources.append((json.loads(ref.read_bytes()),ref.parent,child))
    paths = []
    for report,directory,job_directory in sources:
        for row in report.get('evaluation',{}).get('interfaces',[]):
            if not row.get('nativeInterface'):
                continue
            task = valid_id(row['taskId'])
            revision = valid_id(row.get('revision',report['revision']))
            location = directory/'interfaces'
            if 'revision' in row:
                location = location/revision
            location = location/task
            packet = plain_path(location/'native-interface-result.json',root)
            saved = json.loads(packet.read_bytes())
            if saved['episode']['artifacts']['manifest'] != row['episodeRef'] or saved['termination']['terminationMode'] != 'official_fast_shutdown':
                raise ValueError('interface exit evidence differs')
            if not (root/row['episodeRef']).is_relative_to(location/'episodes'):
                raise ValueError('interface episode outside private output')
            for portable in (location/'native-interface-kit',job_directory/'native-interfaces'/revision/task):
                cache = plain_path(portable/'cache/DerivedDataCache',root)
                if cache.is_dir():
                    paths.append(cache)
    return paths,seals


def register_interface_caches(job, result):
    from runtime.records import atomic_json
    if job.parent.name != 'jobs' or not JOB_NAME.fullmatch(job.name):
        return
    paths,_ = interface_cache_paths(job,result)
    if paths:
        atomic_json(job/'interface-caches.json', {str(p.relative_to(job.parent.parent)):[p.stat().st_dev,p.stat().st_ino]
                                                  for p in paths})


def reap(job, *, dry_run=False, retry=True):
    cache = job/'kit/cache/DerivedDataCache'
    registry = job/'interface-caches.json'
    if not (cache.is_dir() or registry.is_file()) or not sys.platform.startswith('linux') or not shutil.rmtree.avoids_symlink_attacks:
        return
    root = job.parent.parent
    try:
        if job.parent.name != 'jobs' or not JOB_NAME.fullmatch(job.name):
            raise ValueError('unexpected job directory')
        plain_path(job,root)
        with terminal_lock(job):
            paths = [plain_path(cache,root)] if cache.is_dir() else []
            seals = []
            if registry.is_file() and (job/'result.json').is_file():
                registered = json.loads(plain_path(registry,root).read_bytes())
                nested,seals = interface_cache_paths(job,json.loads((job/'result.json').read_bytes()))
                for path in nested:
                    info = path.stat()
                    if registered.get(path.relative_to(root).as_posix()) == [info.st_dev,info.st_ino]:
                        paths.append(path)
            if not paths:
                return
            extra = [p.parent.parent for p in paths if p != cache]
            def check():
                live,blocked,_ = process_snapshot(root,extra) if extra else process_snapshot(root)
                if any(str(p) in blocked for p in extra):
                    raise CacheBusy('live process references private interface directory')
                check_job(job,paths,live,blocked)
            check()
            candidate = job/'candidate.json'
            if candidate.exists():
                seals.append(candidate)
            child_hashes = {p:digest_file(p) for p in seals if p != candidate}
            for seal in seals:
                refs = json.loads(seal.read_bytes())['files']
                prefixes = tuple(str(p.relative_to(root))+'/' for p in paths)
                if any((ref+'/').startswith(prefixes) for ref in refs):
                    raise ValueError('worker artifact references cache')
            receipts = receipt_digests(job)
            before = {p:cache_fingerprint(p,root.stat().st_dev) for p in paths}
            check()
            if (receipts != receipt_digests(job) or any(digest_file(p) != h for p,h in child_hashes.items())
                    or any(v != cache_fingerprint(p,root.stat().st_dev) for p,v in before.items())):
                raise ValueError('cache or receipt changed')
            total = sum(v['allocatedBytes'] for v in before.values())
            if not dry_run:
                for p in paths:
                    shutil.rmtree(p)
                if receipts != receipt_digests(job):
                    raise RuntimeError('job receipts changed during maintenance')
                print('derived cache removed: '+str(total)+' allocated bytes', file=sys.stderr)
            return next(iter(before.values())) if len(paths)==1 else {'allocatedBytes':total,'directories':len(paths)}
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        if retry and isinstance(error, (BlockingIOError, CacheBusy)):
            # A final status poll can overlap publication. Release the lock and recheck everything.
            time.sleep(1)
            return reap(job, dry_run=dry_run, retry=False)
        print('derived cache maintenance skipped: '+str(error), file=sys.stderr)


def sweep(root, *, apply=False):
    root = root.resolve(strict=True)
    for job in sorted(plain_path(root/'jobs',root).iterdir()):
        if not JOB_NAME.fullmatch(job.name) or job.is_symlink() or not job.is_dir():
            continue
        result = reap(job, dry_run=not apply, retry=False)
        if result:
            yield {'jobId':job.name, 'allocatedBytes':result['allocatedBytes'], 'directories':result.get('directories',1)}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--apply',action='store_true',help='remove only verified, unused job caches')
    args = parser.parse_args()
    total = count = 0
    for row in sweep(args.root, apply=args.apply):
        print(json.dumps(row),flush=True)
        total += row['allocatedBytes']
        count += 1
    print(json.dumps({'applied':args.apply,'jobs':count,'allocatedBytes':total}))
