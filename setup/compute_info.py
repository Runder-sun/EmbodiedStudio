"""Bounded, read-only SDK inventory and existing-job resource lookup."""
import json
from pathlib import Path
import re
import subprocess
import sys
import sysconfig


def compute_info(request):
    root = Path(request['root']).resolve()
    sdk = Path(sysconfig.get_paths()['purelib'])/'isaacsim'
    schemas = sorted(str(p) for p in sdk.glob('extscache/omni.usd.schema.physx-*/plugins/*/resources/generatedSchema.usda'))
    result = {'sdkRoot':str(sdk),'python':sys.executable,'physxSchemas':schemas}
    probe = subprocess.run(['nvidia-smi','--query-gpu=index,uuid,memory.free','--format=csv,noheader,nounits'],
                           text=True,capture_output=True,timeout=8,check=True)
    result['devices'] = []
    for line in probe.stdout.splitlines():
        index,uuid,free = (v.strip() for v in line.split(','))
        if not re.fullmatch(r'GPU-[a-fA-F0-9-]{36}',uuid):raise ValueError('invalid GPU identity')
        reservations = []
        for path in (root/'runtime'/('isaac-'+uuid+'-memory')).glob('*.json'):
            try:entry = json.loads(path.read_bytes())
            except FileNotFoundError:continue
            reservations.append({'lease':path.stem,'peakMiB':entry['peakMiB'],'pid':entry['pid'],
                                 'pidPresent':Path('/proc',str(entry['pid'])).exists()})
        result['devices'].append({'index':int(index),'uuid':uuid,'freeMiB':int(free),'reservations':reservations})
    if 'jobId' in request:
        project,job = request['projectId'], request['jobId']
        if not all(re.fullmatch(r'[A-Za-z0-9_-]{1,80}',s) for s in (project,job)):
            raise ValueError('invalid job scope')
        directory = root/'jobs'/job
        if directory.resolve() != directory:raise ValueError('invalid job directory')
        payload = json.loads((directory/'request.json').read_bytes())['payload']
        if payload.get('projectId') != project:raise ValueError('job belongs to another project')
        status = json.loads((directory/'status.json').read_bytes())
        worker = directory/'worker-request.json'
        result['job'] = {'jobId':job,'projectId':project,'state':status['state'],
                         'device':json.loads(worker.read_bytes()).get('device') if worker.is_file() else None}
        owner = directory/'worker-process.json'
        if owner.is_file() and json.loads(owner.read_bytes()).get('cpuOnly'):
            result['job'].update(cpuOnly=True,device=None)
        samples = directory/'gpu-memory.json'
        if samples.is_file():
            result['job']['gpuMemory'] = json.loads(samples.read_bytes())
    return result


if __name__ == '__main__':
    print(json.dumps(compute_info(json.load(sys.stdin)),allow_nan=False))
