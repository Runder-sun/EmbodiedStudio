import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from tests.probe_recovered_video import recovered_frames


class QualificationTests(unittest.TestCase):
    def test_partial_or_unsealed_data_is_not_a_video_source(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root/'records.json').write_text(json.dumps({'status':'running', 'committedCycles':1014}))
            with self.assertRaisesRegex(ValueError, 'completed'):
                recovered_frames(root)
            index = {'status':'completed', 'committedCycles':1014, 'committedBytes':0,
                     'initialSnapshot':{'truth':{'cameraFrames':{}}}}
            (root/'records.json').write_text(json.dumps(index))
            (root/'transitions.jsonl').write_text('')
            with self.assertRaisesRegex(ValueError, 'uncommitted or incomplete'):
                recovered_frames(root)

    @unittest.skipUnless(importlib.util.find_spec('pxr'), 'requires OpenUSD')
    def test_visible_primitive_coverage_and_source_identity(self):
        from pxr import Usd, UsdGeom
        import hashlib
        from tests.probe_preview_geometry_coverage import check
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)/'scene.usda'
            stage = Usd.Stage.CreateNew(str(path))
            UsdGeom.Cube.Define(stage,'/World/cube')
            UsdGeom.Cube.Define(stage,'/World/hidden').CreateVisibilityAttr().Set('invisible')
            UsdGeom.Cube.Define(stage,'/World/guide').CreatePurposeAttr().Set('guide')
            stage.GetRootLayer().Save()
            evidence = {'bindings':[{'usdMesh':'/World/cube'}], 'sourceUsdSha256':hashlib.sha256(path.read_bytes()).hexdigest()}
            self.assertEqual(check(path,evidence)['visibleSourcePrimitives'],1)
            with self.assertRaises(AssertionError):
                check(path,dict(evidence,bindings=[]))
            with self.assertRaises(AssertionError):
                check(path,dict(evidence,sourceUsdSha256='0'*64))
