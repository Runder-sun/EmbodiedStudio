"""SYSTEM_VERIFICATION_ONLY: export completeness, not generated scene acceptance."""
import argparse
import hashlib
import json
from pathlib import Path


def check(source, evidence):
    from pxr import Usd, UsdGeom
    stage = Usd.Stage.Open(str(source))
    expected = {str(prim.GetPath()) for prim in
                Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies())
                if prim.IsA(UsdGeom.Gprim)
                and UsdGeom.Imageable(prim).ComputeVisibility() != 'invisible'
                and UsdGeom.Imageable(prim).ComputePurpose() in ('default', 'render')}
    actual = {row['usdMesh'] for row in evidence['bindings']}
    missing, extra = expected - actual, actual - expected
    assert not missing, f'{len(missing)} visible native primitives omitted: {sorted(missing)[:6]}'
    assert not extra, f'Non-render source geometry added: {sorted(extra)[:6]}'
    assert hashlib.sha256(source.read_bytes()).hexdigest() == evidence['sourceUsdSha256']
    return {'purpose': 'SYSTEM_VERIFICATION_ONLY', 'visibleSourcePrimitives': len(expected),
            'exportedPrimitives': len(actual), 'sourceUnchanged': True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.source, json.loads(args.evidence.read_text()))))
