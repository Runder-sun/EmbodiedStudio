"""Composed USD checks for the isolated collection stage, without claiming rendered-image equivalence."""
import tempfile
import unittest
from pathlib import Path


class ParallelLightingTests(unittest.TestCase):
    def test_one_reference_per_static_source_preserves_parent_transform_and_intensity(self):
        from pxr import Gf, Usd, UsdGeom, UsdLux
        from runtime.batched_camera import share_static_lights
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'lights.usda'
            source=Usd.Stage.CreateNew(str(path))
            root=UsdGeom.Xform.Define(source,'/World/rig')
            root.AddTranslateOp().Set(Gf.Vec3d(3,4,5))
            shade=UsdLux.SphereLight.Define(source,'/World/rig/key')
            shade.CreateIntensityAttr(1234.)
            UsdGeom.Xformable(shade).AddTranslateOp().Set(Gf.Vec3d(1,-2,.5))
            UsdLux.DomeLight.Define(source,'/World/fill')
            source.GetRootLayer().Save()
            stage=Usd.Stage.CreateInMemory()
            copied=share_static_lights(stage,source,path)
            self.assertEqual(set(copied),{'/World/rig/key','/World/fill'})
            lights=[p for p in stage.Traverse() if p.HasAPI(UsdLux.LightAPI)]
            self.assertEqual(len(lights),2)
            result=next(p for p in lights if p.IsA(UsdLux.SphereLight))
            cache=UsdGeom.XformCache()
            self.assertEqual(cache.GetLocalToWorldTransform(result),cache.GetLocalToWorldTransform(shade.GetPrim()))
            self.assertEqual(UsdLux.LightAPI(result).GetIntensityAttr().Get(),1234.)

    def test_robot_mounted_light_cannot_be_shared_across_independent_episodes(self):
        from pxr import Usd, UsdGeom, UsdLux, UsdPhysics
        from runtime.batched_camera import share_static_lights
        source=Usd.Stage.CreateInMemory()
        body=UsdGeom.Xform.Define(source,'/World/link')
        UsdPhysics.RigidBodyAPI.Apply(body.GetPrim())
        UsdLux.SphereLight.Define(source,'/World/link/lamp')
        with self.assertRaisesRegex(ValueError,'moving light'):
            share_static_lights(Usd.Stage.CreateInMemory(),source,Path('/unused'))
