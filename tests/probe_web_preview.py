"""SYSTEM_VERIFICATION_ONLY: unseen robot-free scenes exercise generic preview conversion."""
import argparse,hashlib,json,sys,traceback
from io import BytesIO
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument("--runtime-root",type=Path,default=Path(__file__).resolve().parents[1]);p.add_argument("--output",type=Path,required=True)
a=p.parse_args();a.output.mkdir(parents=True,exist_ok=False);sys.path.insert(0,str(a.runtime_root))
from runtime import simulation
simulation._ensure_app()
import numpy as np
from PIL import Image,ImageCms
from pxr import Gf,Sdf,Usd,UsdGeom,UsdShade
sha=lambda p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
receipts=[]
try:
    for number in range(2):
        directory=a.output/("unseen-"+str(number));directory.mkdir(exist_ok=True)
        texture=directory/"color_asset.png"
        values=np.zeros((8,8,3),dtype=np.uint8);values[:,:,0]=np.arange(8)*18+32
        values[:,:,1]=120;values[:,:,2]=220
        Image.fromarray(values,"RGB").save(texture,format="JPEG",quality=98,
            icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
        source=directory/"scene-source.usda";stage=Usd.Stage.CreateNew(str(source))
        stage.SetDefaultPrim(UsdGeom.Xform.Define(stage,"/World").GetPrim())
        UsdGeom.SetStageMetersPerUnit(stage,1);UsdGeom.SetStageUpAxis(stage,"Z")
        parent=UsdGeom.Xform.Define(stage,"/World/new_layout")
        parent.AddTranslateOp().Set(Gf.Vec3d(.3*number,-.2,.4));parent.AddRotateZOp().Set(17.+number*11)
        group=UsdGeom.Xform.Define(stage,"/World/new_layout/novel_assembly")
        material=UsdShade.Material.Define(stage,"/World/Materials/NovelSurface")
        shader=UsdShade.Shader.Define(stage,"/World/Materials/NovelSurface/Shader")
        shader.CreateIdAttr("UsdPreviewSurface");shader.CreateInput("roughness",Sdf.ValueTypeNames.Float).Set(.6)
        shader.CreateOutput("surface",Sdf.ValueTypeNames.Token)
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(),"surface")
        uv=UsdShade.Shader.Define(stage,"/World/Materials/NovelSurface/UV")
        uv.CreateIdAttr("UsdPrimvarReader_float2");uv.CreateInput("varname",Sdf.ValueTypeNames.Token).Set("st")
        uv.CreateOutput("result",Sdf.ValueTypeNames.Float2)
        for name in ["color","normal"]:
            tex=UsdShade.Shader.Define(stage,"/World/Materials/NovelSurface/"+name)
            tex.CreateIdAttr("UsdUVTexture");tex.CreateInput("file",Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(texture)))
            tex.CreateInput("st",Sdf.ValueTypeNames.Float2).ConnectToSource(uv.ConnectableAPI(),"result")
            tex.CreateOutput("rgb",Sdf.ValueTypeNames.Float3)
            shader.CreateInput("diffuseColor" if name=="color" else "normal",
                Sdf.ValueTypeNames.Color3f if name=="color" else Sdf.ValueTypeNames.Normal3f).ConnectToSource(tex.ConnectableAPI(),"rgb")
        cube=UsdGeom.Mesh.Define(stage,"/World/new_layout/novel_assembly/quad_object")
        points=[[-.3,-.2,-.1],[.3,-.2,-.1],[.3,.2,-.1],[-.3,.2,-.1],[-.3,-.2,.1],[.3,-.2,.1],[.3,.2,.1],[-.3,.2,.1]]
        faces=[0,3,2,1,4,5,6,7,0,1,5,4,1,2,6,5,2,3,7,6,3,0,4,7]
        cube.CreatePointsAttr([Gf.Vec3f(*v) for v in points]);cube.CreateFaceVertexCountsAttr([4]*6);cube.CreateFaceVertexIndicesAttr(faces)
        cube.CreateSubdivisionSchemeAttr("none")
        UsdGeom.PrimvarsAPI(cube).CreatePrimvar("st",Sdf.ValueTypeNames.TexCoord2fArray,"faceVarying").Set([Gf.Vec2f(*v) for v in [[0,0],[1,0],[1,1],[0,1]]*6])
        UsdShade.MaterialBindingAPI.Apply(cube.GetPrim()).Bind(material)
        poly=UsdGeom.Mesh.Define(stage,"/World/new_layout/novel_assembly/retained_branch/concave_face")
        poly.CreatePointsAttr([Gf.Vec3f(*v) for v in [[.7,0,0],[1.2,0,0],[1.2,.4,0],[.9,.15,0],[.7,.4,0]]])
        poly.CreateFaceVertexCountsAttr([5]);poly.CreateFaceVertexIndicesAttr([0,1,2,3,4]);poly.CreateSubdivisionSchemeAttr("none")
        plain=UsdShade.Material.Define(stage,"/World/Materials/Plain")
        plain_shader=UsdShade.Shader.Define(stage,"/World/Materials/Plain/Shader");plain_shader.CreateIdAttr("UsdPreviewSurface")
        plain_shader.CreateOutput("surface",Sdf.ValueTypeNames.Token);plain.CreateSurfaceOutput().ConnectToSource(plain_shader.ConnectableAPI(),"surface")
        UsdShade.MaterialBindingAPI.Apply(poly.GetPrim()).Bind(plain)
        unbound=UsdGeom.Mesh.Define(stage,"/World/default_surface")
        unbound.CreatePointsAttr([Gf.Vec3f(0,0,0),Gf.Vec3f(.1,0,0),Gf.Vec3f(0,.1,0)])
        unbound.CreateFaceVertexCountsAttr([3]);unbound.CreateFaceVertexIndicesAttr([0,1,2]);unbound.CreateSubdivisionSchemeAttr("none")
        UsdGeom.PrimvarsAPI(unbound).CreatePrimvar("displayColor",Sdf.ValueTypeNames.Color3fArray,"constant").Set([Gf.Vec3f(.17+.05*number,.37,.63)])
        stage.GetRootLayer().Save();stage=None
        before={str(p):sha(p) for p in [source,texture]}
        record={"purpose":"SYSTEM_VERIFICATION_ONLY","scene":"unseen-"+str(number),"robotCount":0,"newPhysicsExecution":False}
        try:
            evidence=simulation.export_preview(source,directory/"preview.glb",{"objectPaths":{"assembly":"/World/new_layout/novel_assembly"}})
            if evidence["visibleMeshes"]!=3 or not evidence["originalBinaryPreservedAsPrefix"]:
                raise ValueError("Incomplete generic preview coverage")
            record.update(passed=True,evidence=evidence)
        except Exception as e:record.update(passed=False,error=f"{type(e).__name__}: {e}",traceback=traceback.format_exc())
        record["sourceHashesBefore"]=before;record["sourceHashesAfter"]={str(p):sha(p) for p in [source,texture]}
        assert record["sourceHashesBefore"]==record["sourceHashesAfter"]
        receipts.append(record);(a.output/"receipt.json").write_text(json.dumps(receipts,indent=2))
        print(record["scene"],record["passed"],record.get("error"),flush=True)
    code = 0 if len(receipts) == 2 and all(row['passed'] for row in receipts) else 1
except BaseException:
    traceback.print_exc()
    code = 1
simulation.shutdown(code)
raise SystemExit(code)
