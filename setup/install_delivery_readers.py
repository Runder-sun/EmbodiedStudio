"""Install the official CPU readers used by the Studio delivery receiver."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen


HARBOR = 'harbor-0.24.0-py3-none-any.whl'
HARBOR_URL = 'https://files.pythonhosted.org/packages/9e/63/0e3d788e8d1ed116125507c6a01e3fb95cf82be71f2ea7040a1458709d21/' + HARBOR
HARBOR_HASH = '23b7ba616a3aae4eff561ced5e2c51c7186f2981e53a770dea9c689d3969877c'
REVISION = 'd309eaecc18acf4152a830a895a6984b8ac71b05'
ROBOMIMIC = 'robomimic-' + REVISION
ARCHIVE_HASH = '840d2ce9a4761be3a757500ed26ae6b598639374447bb4499ba6f154ac0a42f2'
CHECK = """
import json, sys
from pathlib import Path
from importlib.metadata import version
wheel, repo = map(Path, sys.argv[1:])
sys.path[:0] = [str(wheel), str(repo)]
from harbor.models.trajectories import Trajectory
from harbor.utils.trajectory_validator import TrajectoryValidator
from robomimic.utils.dataset import SequenceDataset
from lerobot.datasets.lerobot_dataset import LeRobotDataset
import h5py, av, torch
import inspect
assert Path(inspect.getfile(SequenceDataset)).is_relative_to(repo)
assert str(inspect.getfile(Trajectory)).startswith(str(wheel) + '/')
assert torch.version.cuda is None
print(json.dumps({n: version(n) for n in ('lerobot','h5py','harbor','torch','av','pydantic')}))
"""


def download(url, destination, digest):
    with urlopen(url, timeout=120) as response, destination.open('xb') as output:
        shutil.copyfileobj(response, output)
    if sha256(destination.read_bytes()).hexdigest() != digest:
        raise ValueError('upstream checksum mismatch: ' + destination.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data_root', type=Path, help='configured remoteRoot on the Linux compute host')
    parser.add_argument('--check', action='store_true', help='check existing tools without installing')
    args = parser.parse_args()
    root = args.data_root.resolve()
    tools = root / 'tools/delivery-readers-v1'
    prefix = root / 'envs/delivery-readers-v1'
    python = prefix / 'bin/python'
    if args.check:
        if not python.is_file():
            parser.exit(1, 'Missing receiver interpreter: ' + str(python) + '\n')
    else:
        if platform.system() != 'Linux' or platform.machine() != 'x86_64' or sys.version_info[:2] != (3, 12):
            parser.error('run on the compute host with Linux x86-64 Python 3.12')
        # Claim both destinations before installation so a retry never modifies an existing deployment.
        if tools.exists() or prefix.exists():
            parser.error('destination exists; use --check, or move the incomplete installation aside')
        tools.mkdir(parents=True)
        prefix.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tools) as temporary:
            stage = Path(temporary)
            download(HARBOR_URL, stage / HARBOR, HARBOR_HASH)
            archive = stage / 'source.tar.gz'
            download('https://codeload.github.com/ARISE-Initiative/robomimic/tar.gz/' + REVISION,
                     archive, ARCHIVE_HASH)
            with tarfile.open(archive) as source:
                source.extractall(stage, filter='data')
            (stage / ROBOMIMIC).rename(tools / ROBOMIMIC)
            (stage / HARBOR).rename(tools / HARBOR)
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(prefix)], check=True)
        requirements = Path(__file__).resolve().parents[1] / 'examples/delivery-requirements.txt'
        subprocess.run([sys.executable, '-m', 'pip', '--python', str(python), 'install',
                        '-r', str(requirements)], check=True)
    result = subprocess.run([str(python), '-I', '-B', '-c', CHECK, str(tools / HARBOR),
                             str(tools / ROBOMIMIC)], check=True, stdout=subprocess.PIPE, text=True)
    versions = json.loads(result.stdout.splitlines()[-1])
    if not args.check:
        (tools / 'environment.json').write_text(json.dumps(dict(versions=versions, harborSha256=HARBOR_HASH,
            robomimicRevision=REVISION, robomimicArchiveSha256=ARCHIVE_HASH), indent=2) + '\n')
    print(json.dumps(versions))


if __name__ == '__main__':
    main()
