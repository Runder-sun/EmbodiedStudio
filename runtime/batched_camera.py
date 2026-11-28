"""One synchronized native RGB read per tiled render product and reference."""
from contextlib import ExitStack, contextmanager

import numpy as np


class TiledRGB:
    def __init__(self, sensor, paths, resolution, buffer):
        actual = list(sensor.camera.paths)
        if len(set(paths)) != len(paths) or len(paths) != len(actual) or set(paths) != set(actual):
            raise ValueError('tiled sensor cameras differ from the requested paths')
        self.indices = {path: i for i, path in enumerate(actual)}
        self.sensor, self.buffer = sensor, buffer
        self.shape = (len(paths), *resolution, 3)
        self.reference, self.pixels = None, None

    def read_rendered_pixels(self):
        data, _ = self.sensor.get_data('rgb', out=self.buffer)
        if data is None:
            return None
        pixels = data.numpy().copy()
        if pixels.shape != self.shape or pixels.dtype != np.uint8:
            raise ValueError('native tiled RGB buffer has the wrong size or type')
        return pixels

    def rgb(self, path, reference):
        if not reference:
            return None
        if self.reference != reference:
            pixels = self.read_rendered_pixels()
            if pixels is None:
                return None
            self.pixels, self.reference = pixels, dict(reference)
        return self.pixels[self.indices[path]]


def share_static_lights(stage, original, source):
    """Reference each frozen world light once when all replicas occupy the same coordinates."""
    from pxr import Usd, UsdGeom, UsdLux, UsdPhysics
    cache = UsdGeom.XformCache(Usd.TimeCode.Default())
    paths = []
    for prim in original.Traverse():
        if not prim.HasAPI(UsdLux.LightAPI):
            continue
        path = str(prim.GetPath())
        if not path.startswith('/World/') or any(path.startswith(previous+'/') for previous in paths):
            raise ValueError('nested or external light binding requires independent qualification')
        if any(child.IsA(UsdGeom.Gprim) for child in Usd.PrimRange(prim)):
            raise ValueError('emitting scene geometry cannot be replaced by a shared world light')
        ancestor = prim
        while ancestor and not ancestor.IsPseudoRoot():
            transform = UsdGeom.Xformable(ancestor)
            if (ancestor.HasAPI(UsdPhysics.RigidBodyAPI) or ancestor.HasAPI(UsdPhysics.ArticulationRootAPI)
                    or transform and transform.TransformMightBeTimeVarying()):
                raise ValueError('a moving light requires its own episode-specific rendering')
            ancestor = ancestor.GetParent()
        if any(attr.GetNumTimeSamples() or attr.GetConnections() for attr in prim.GetAttributes()):
            raise ValueError('animated or connected light inputs need independent qualification')
        if any(rel.GetTargets() for rel in prim.GetRelationships()):
            raise ValueError('linked lights need independent qualification')
        parent = UsdGeom.Xform.Define(stage,'/World/sharedLights/light_'+str(len(paths)))
        parent.AddTransformOp().Set(cache.GetLocalToWorldTransform(prim.GetParent()))
        light = stage.OverridePrim(str(parent.GetPath())+'/source')
        light.GetReferences().AddReference(str(source), path)
        paths.append(path)
    return paths


@contextmanager
def tiled_resources(stage, specs, control_rate):
    """One owner for the shared product, its clock annotators and GPU buffer."""
    import omni.replicator.core as rep
    import warp as wp
    from isaacsim.core.experimental.objects import Camera
    from isaacsim.core.experimental.utils.backend import use_backend
    from isaacsim.sensors.experimental.rtx import TiledCameraSensor
    from runtime.simulation import _verify_native_camera

    paths = [spec['primPath'] for spec in specs]
    width, height = specs[0]['resolution']
    if any(spec['resolution'] != [width, height] or spec['rateHz'] != specs[0]['rateHz']
           or spec.get('modalities') != ['rgb'] for spec in specs):
        raise ValueError('tiled cameras must share resolution, sampling rate and RGB modality')
    with ExitStack() as cleanup:
        with use_backend('usd', raise_on_unsupported=True, raise_on_fallback=True):
            camera = Camera(paths, reset_xform_op_properties=False)
            sensor = TiledCameraSensor(camera, resolution=(height, width), annotators=['rgb'])
        cleanup.callback(sensor._invalidate_sensor)
        for spec in specs:
            _verify_native_camera(stage, spec, control_rate)
        batch = TiledRGB(sensor, paths, (height, width),
                         wp.empty((len(paths),height,width,3), dtype=wp.uint8, device='cuda:0'))
        product = str(sensor.render_product.GetPath())
        reference = rep.AnnotatorRegistry.get_annotator('ReferenceTime', device='cpu')
        clock = rep.AnnotatorRegistry.get_annotator('IsaacReadSimulationTime', init_params={'resetOnStop':True}, device='cpu')
        for annotator in (reference, clock):
            annotator.attach([product])
            cleanup.callback(annotator.detach)
        yield {path: dict(seen=set(), frameCount=0, writer=None, product=product, reference=reference,
                          read_time=clock, tile=batch, tileIndex=batch.indices[path]) for path in paths}
