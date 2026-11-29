"""CPU-only partial native Franka material diagnosis. Never starts Kit.

Known fixture only: visible triangle meshes, materialBind subsets and constant
locked OmniPBR. Geometry mapping follows Astra's executed triangle multiset audit.
Emission and complete BSDF equivalence remain unverified, even after CPU success.
"""
import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import struct

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade


MDL_ROOT = None  # Supplied by the operator for this locked-material qualification.
MDL_HASHES = {'OmniPBR.mdl': 'd384fc800f120e3cad1b7ca8837f9c554f9c34343d194813fca27caa493001f2',
              'OmniPBR_ClearCoat.mdl': '687fce3f0693146b91495f04407a7c38c78f6b9262b63621f44b4b1f09110469',
              'OmniPBRBase.mdl': '701f37299b44106842bdbe025de52eedec391e35b038f61c4ed4d25bd98e7db1'}
AUTHOR_INPUTS = {'diffuse_color_constant', 'diffuse_tint', 'reflection_roughness_constant', 'metallic_constant',
                 'specular_level', 'enable_emission', 'emissive_color', 'emissive_intensity'}
SPECULAR_SOURCE = 'https://github.com/KhronosGroup/glTF/tree/main/extensions/2.0/Khronos/KHR_materials_specular'


def artifact_digest(path):
    with path.open('rb') as stream:
        content = stream.read()
        os.fsync(stream.fileno())
    return {'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}

def glb_document(path):
    raw = path.read_bytes()
    magic, version, length = struct.unpack_from('<4sII', raw)
    if magic != b'glTF' or version != 2 or length != len(raw):
        raise ValueError('Invalid GLB header.')
    offset, document, binary = 12, None, None
    while offset < len(raw):
        chunk_length, kind = struct.unpack_from('<I4s', raw, offset)
        chunk = raw[offset + 8:offset + 8 + chunk_length]
        if kind == b'JSON':
            document = json.loads(chunk)
        elif kind == b'BIN\x00':
            binary = chunk
        offset += 8 + chunk_length
    if document is None or binary is None:
        raise ValueError('GLB must contain JSON and embedded binary data.')
    return document, binary

def write_glb(path, document, binary):
    encoded = json.dumps(document, separators=(',', ':')).encode()
    encoded += b' ' * (-len(encoded) % 4)
    length = 12 + 8 + len(encoded) + 8 + len(binary)
    path.write_bytes(struct.pack('<4sII', b'glTF', 2, length)
                     + struct.pack('<I4s', len(encoded), b'JSON') + encoded
                     + struct.pack('<I4s', len(binary), b'BIN\x00') + binary)

def write_json(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w') as stream:
        stream.write(json.dumps(value, indent=2, allow_nan=False, default=lambda item: item.tolist()) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def locked_defaults():
    hashes = {name: artifact_digest(MDL_ROOT / name)['sha256'] for name in MDL_HASHES}
    if hashes != MDL_HASHES:
        raise ValueError('Locked MDL source hash changed')
    text = (MDL_ROOT / 'OmniPBR.mdl').read_text()
    defaults = {}
    pattern = r'^\s*(?:uniform\s+)?(color|float|bool)\s+(\w+)\s*=\s*(color\([^)]*\)|float\([^)]*\)|true|false|[-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*\[\['
    for kind, name, expression in re.findall(pattern, text, re.M):
        if kind == 'bool':
            defaults[name] = expression == 'true'
        else:
            arguments = expression[expression.index('(')+1:-1] if '(' in expression else expression
            values = [float(value.strip()) for value in arguments.split(',')]
            defaults[name] = (values * 3 if len(values) == 1 else values) if kind == 'color' else values[0]
    if not AUTHOR_INPUTS.issubset(defaults):
        raise ValueError('Locked MDL default declarations were not parsed')
    for name, expected in {'enable_opacity': False, 'ao_to_diffuse': 0, 'enable_ORM_texture': False,
                           'reflection_roughness_texture_influence': 0, 'metallic_texture_influence': 0,
                           'round_edges_radius': 0}.items():
        if defaults.get(name) != expected:
            raise ValueError(f'Unsupported locked default branch: {name}')
    return defaults, hashes


def effective_material(material, defaults):
    sources = [(output, output.GetConnectedSource()) for output in material.GetSurfaceOutputs()]
    sources = [(output, source) for output, source in sources if source]
    if len(sources) != 1 or sources[0][0].GetFullName() != 'outputs:mdl:surface':
        raise ValueError('Unknown or ambiguous material surface shader')
    shader = UsdShade.Shader(sources[0][1][0].GetPrim())
    prim = shader.GetPrim()
    asset = prim.GetAttribute('info:mdl:sourceAsset').Get()
    if (prim.GetAttribute('info:implementationSource').Get() != 'sourceAsset' or asset is None
            or Path(asset.resolvedPath or asset.path).resolve() != (MDL_ROOT / 'OmniPBR.mdl').resolve()
            or prim.GetAttribute('info:mdl:sourceAsset:subIdentifier').Get() != 'OmniPBR'):
        raise ValueError('Unknown shader; only locked OmniPBR is supported')
    values, authored = dict(defaults), {}
    for item in shader.GetInputs():
        name = str(item.GetBaseName())
        if item.GetAttr().GetConnections():
            raise ValueError(f'New input connection is unsupported: {name}')
        if name not in AUTHOR_INPUTS:
            raise ValueError(f'Unsupported new MDL input: {name}')
        value = item.Get()
        if value is None:
            raise ValueError(f'Authored MDL input has no constant value: {name}')
        value = list(map(float, value)) if str(item.GetTypeName()) == 'color3f' else value
        values[name], authored[name] = value, value
    rgb = np.asarray(values['diffuse_color_constant']) * np.asarray(values['diffuse_tint'])
    rough, metal, spec = [float(values[name]) for name in
                          ('reflection_roughness_constant', 'metallic_constant', 'specular_level')]
    if rgb.shape != (3,) or not np.isfinite(rgb).all() or not np.all((rgb >= 0) & (rgb <= 1)):
        raise ValueError('Constant linear RGB is outside the supported finite unit range')
    if not all(math.isfinite(value) and 0 <= value <= 1 for value in (rough, metal, spec)) or spec != .5:
        raise ValueError('Unsupported constant roughness/metallic/specular branch')
    return {'sourceMaterial': str(material.GetPath()), 'sourceShader': str(shader.GetPath()),
            'materialName': material.GetPrim().GetName(), 'authoredInputs': authored,
            'rgbLinear': rgb.tolist(), 'roughness': rough, 'metallic': metal, 'specularLevel': spec,
            'rgbUsesMdlDefault': 'diffuse_color_constant' not in authored,
            'emissionEnabled': bool(values['enable_emission']), 'emissiveColor': values['emissive_color'],
            'emissiveIntensity': float(values['emissive_intensity']), 'opacityEffective': 1,
            'emissionCalibrationVerified': False}


def index_nodes(document):
    nodes, paths, worlds, visited, locals = document['nodes'], {}, {}, set(), {}

    def visit(index, prefix, parent):
        if not 0 <= index < len(nodes) or index in visited:
            raise ValueError('Malformed or multiply-owned GLB hierarchy')
        visited.add(index)
        node = nodes[index]
        path = prefix + '/' + node.get('name', str(index))
        if path in paths:
            raise ValueError('Duplicate full GLB node path; names cannot identify a unique subset')
        paths[path] = index
        if 'matrix' in node:
            local = np.asarray(node['matrix']).reshape(4, 4, order='F')
        else:
            x, y, z, w = node.get('rotation', [0, 0, 0, 1])
            rotation = np.array([[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                                 [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
                                 [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]])
            local = np.eye(4)
            local[:3, :3] = rotation @ np.diag(node.get('scale', [1, 1, 1]))
            local[:3, 3] = node.get('translation', [0, 0, 0])
        if not np.isfinite(local).all():
            raise ValueError('Nonfinite GLB node matrix')
        locals[index] = local
        worlds[index] = parent @ local
        for child in node.get('children', []):
            visit(child, path, worlds[index])
    roots = document['scenes'][document.get('scene', 0)]['nodes']
    for index in roots:
        visit(index, '', np.eye(4))
    if len(roots) != 1 or nodes[roots[0]].get('name') != 'World':
        raise ValueError('Unknown GLB root shape; require the verified single World root')
    outer = roots[0]
    children = nodes[outer].get('children', [])
    world_children = [index for index in children if nodes[index].get('name') == 'World']
    if world_children:
        conversion = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]])
        allowed = {'name', 'children', 'matrix', 'translation', 'rotation', 'scale'}
        if (len(children) != 1 or len(world_children) != 1 or not set(nodes[outer]).issubset(allowed)
                or not np.allclose(locals[outer], conversion, atol=1e-12, rtol=0)):
            raise ValueError('Unverified outer World wrapper transform or payload')
        inner = world_children[0]
        descendants = nodes[inner].get('children', [])
        if (not set(nodes[inner]).issubset(allowed) or not np.allclose(locals[inner], np.eye(4), atol=1e-12, rtol=0)
                or len(descendants) != 4 or {nodes[index].get('name') for index in descendants} != {'franka', 'ground', 'table', 'cube'}):
            raise ValueError('Unverified inner World wrapper transform or namespace')
        aliases = {path.replace('/World/World/', '/World/', 1): index for path, index in paths.items()
                   if path.startswith('/World/World/')}
        if set(aliases) & set(paths):
            raise ValueError('Ambiguous canonical World wrapper alias')
        paths.update(aliases)
    return paths, worlds


def inspect_native_geometry(usd_path, document, binary):
    """Return exact full-path indices and geometry-based subset mapping; no name-only match."""
    paths, worlds = index_nodes(document)
    stage = Usd.Stage.Open(str(usd_path))
    if stage is None:
        raise ValueError('Frozen USD did not open')
    mapping, mesh_count, maximum_error = [], 0, 0.0

    def accessor(index):
        spec = document['accessors'][index]
        view = document['bufferViews'][spec['bufferView']]
        if 'sparse' in spec or view.get('buffer', 0) != 0:
            raise ValueError('Unsupported accessor storage')
        dtype = np.dtype({5126: '<f4', 5125: '<u4', 5123: '<u2', 5121: 'u1'}[spec['componentType']])
        width = {'VEC3': 3, 'VEC2': 2, 'SCALAR': 1, 'VEC4': 4}[spec['type']]
        count, stride = spec['count'], view.get('byteStride', width*dtype.itemsize)
        relative = spec.get('byteOffset', 0)
        begin = view.get('byteOffset', 0) + relative
        length = (count-1)*stride + width*dtype.itemsize
        if count <= 0 or relative < 0 or stride < width*dtype.itemsize or relative+length > view['byteLength'] or begin+length > len(binary):
            raise ValueError('Malformed accessor range')
        return np.ndarray((count, width), dtype=dtype, buffer=binary, offset=begin,
                          strides=(stride, dtype.itemsize)).copy()

    def signature(triangles):
        if not np.isfinite(triangles).all():
            raise ValueError('Nonfinite triangle positions')
        rows = [tuple(sorted(tuple(round(float(value), 6) for value in point) for point in tri)) for tri in triangles]
        return hashlib.sha256(repr(sorted(rows)).encode()).hexdigest()

    conversion = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]])
    for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
        path = str(prim.GetPath())
        if not path.startswith('/World/franka/') or not prim.IsA(UsdGeom.Mesh):
            continue
        if UsdGeom.Imageable(prim).ComputeVisibility() == UsdGeom.Tokens.invisible:
            continue
        mesh_count += 1
        mesh = UsdGeom.Mesh(prim)
        points = np.asarray(mesh.GetPointsAttr().Get())
        counts = np.asarray(mesh.GetFaceVertexCountsAttr().Get())
        indices = np.asarray(mesh.GetFaceVertexIndicesAttr().Get())
        if not np.all(counts == 3) or len(indices) != 3*len(counts) or np.any(indices < 0) or np.any(indices >= len(points)):
            raise ValueError('Known fixture requires valid triangle faces')
        triangles = points[indices.reshape(-1, 3)]
        node_index = paths.get(path)
        if node_index is None or 'mesh' not in document['nodes'][node_index]:
            raise ValueError('Full mesh hierarchy is missing from GLB')
        world_error = float(np.max(np.abs(worlds[node_index] - conversion @ np.asarray(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(0)).T)))
        maximum_error = max(maximum_error, world_error)
        if world_error > 1e-6:
            raise ValueError('Frozen USD/GLB world matrix mismatch')
        mesh_index = document['nodes'][node_index]['mesh']
        primitives = document['meshes'][mesh_index]['primitives']
        candidates = []
        for index, primitive in enumerate(primitives):
            if primitive.get('mode', 4) != 4:
                raise ValueError('Nontriangle GLB primitive')
            pos = accessor(primitive['attributes']['POSITION'])
            ids = accessor(primitive['indices']).reshape(-1) if 'indices' in primitive else np.arange(len(pos))
            if len(ids) % 3 or np.any(ids < 0) or np.any(ids >= len(pos)):
                raise ValueError('Malformed primitive triangle indices')
            material_index = primitive['material']
            if not 0 <= material_index < len(document['materials']):
                raise ValueError('Invalid GLB material binding')
            candidates.append((index, signature(pos[ids.reshape(-1, 3)]), material_index))
        used = set()
        for child in prim.GetChildren():
            if not child.IsA(UsdGeom.Subset):
                continue
            subset = UsdGeom.Subset(child)
            faces = np.asarray(subset.GetIndicesAttr().Get())
            if (str(subset.GetElementTypeAttr().Get()) != 'face' or faces.ndim != 1 or not len(faces)
                    or len(set(faces.tolist())) != len(faces) or np.any(faces < 0) or np.any(faces >= len(triangles))):
                raise ValueError('Malformed USD material subset')
            target = signature(triangles[faces])
            matches = [candidate for candidate in candidates if candidate[1] == target]
            if len(matches) != 1 or matches[0][0] in used:
                raise ValueError('Wrong or ambiguous subset geometry mapping')
            primitive_index, _, material_index = matches[0]
            used.add(primitive_index)
            material, _ = UsdShade.MaterialBindingAPI(child).ComputeBoundMaterial()
            if not material or material.GetPrim().GetName() != document['materials'][material_index].get('name'):
                raise ValueError('Subset material binding does not match geometry-derived GLB primitive')
            mapping.append({'subset': str(child.GetPath()), 'faces': len(faces), 'meshPath': path,
                            'nodeIndex': node_index, 'glbMesh': mesh_index, 'glbPrimitive': primitive_index,
                            'glbMaterialIndex': material_index, 'sourceMaterial': str(material.GetPath()),
                            'exportedMaterialName': material.GetPrim().GetName(), 'triangleSignature': target})
        if used != set(range(len(primitives))):
            raise ValueError('Unmapped GLB primitive')
    if mesh_count != 11 or len(mapping) != 44:
        raise ValueError('Incomplete locked native Franka mesh/subset fixture')
    return {'nodePaths': paths, 'mapping': mapping, 'meshCount': mesh_count, 'subsetCount': len(mapping),
            'uniquePrimitiveCount': len({(row['glbMesh'], row['glbPrimitive']) for row in mapping}),
            'maximumWorldMatrixError': maximum_error, 'positionToleranceLocal': 1e-6,
            'geometryScope': 'local triangle position multiset plus world matrices; no winding, normals, HOME or execution proof'}


def source_by_index(usd_path, geometry, defaults):
    stage, result = Usd.Stage.Open(str(usd_path)), {}
    for row in geometry['mapping']:
        source = effective_material(UsdShade.Material(stage.GetPrimAtPath(row['sourceMaterial'])), defaults)
        index = row['glbMaterialIndex']
        if index in result:
            for key in ('rgbLinear', 'roughness', 'metallic', 'specularLevel', 'emissionEnabled', 'emissiveColor', 'emissiveIntensity'):
                if result[index][key] != source[key]:
                    raise ValueError('One GLB material index has conflicting source bindings')
        else:
            result[index] = source
    return result


def repair_constants(document, sources):
    derived, changes = copy.deepcopy(document), []
    for index, source in sources.items():
        material = derived['materials'][index]
        pbr = material.setdefault('pbrMetallicRoughness', {})
        if any(key in pbr for key in ('baseColorTexture', 'metallicRoughnessTexture')) or any(key in material for key in ('normalTexture', 'occlusionTexture')):
            raise ValueError('Unexpected texture in known constant material')
        rgba = pbr.get('baseColorFactor', [1, 1, 1, 1])
        if len(rgba) != 4 or rgba[3] != source['opacityEffective']:
            raise ValueError('Unexpected effective opacity')
        if not np.allclose(rgba[:3], source['rgbLinear'], atol=2e-7, rtol=0):
            if 'baseColorFactor' in pbr or not source['rgbUsesMdlDefault']:
                raise ValueError('Unexpected existing RGB; not the proven missing MDL default')
            pbr['baseColorFactor'] = [*source['rgbLinear'], rgba[3]]
            changes.append({'materialIndex': index, 'field': 'baseColorFactor', 'source': source['rgbLinear']})
        for field, key in [('roughnessFactor', 'roughness'), ('metallicFactor', 'metallic')]:
            current = pbr.get(field, 1)
            expected = source[key]
            if not math.isfinite(current):
                raise ValueError('Nonfinite existing factor')
            if abs(current - expected) <= 2e-7:
                continue
            known_loss = field == 'roughnessFactor' and field not in pbr
            known_loss |= field == 'metallicFactor' and field in pbr and current == 0 and expected > 0
            if not known_loss:
                raise ValueError(f'Unexpected existing {field}; refusing overwrite')
            pbr[field] = expected
            changes.append({'materialIndex': index, 'field': field, 'source': expected})
    return derived, changes


def assert_preserved(original, derived, sources, specular=False):
    if {key: value for key, value in original.items() if key != 'materials'} != {key: value for key, value in derived.items() if key != 'materials'}:
        raise ValueError('Geometry, transforms, accessors or primitive bindings changed')
    for index, (before, after) in enumerate(zip(original['materials'], derived['materials'])):
        if index not in sources:
            if before != after:
                raise ValueError('Unmapped material was changed')
            continue
        before, after = copy.deepcopy(before), copy.deepcopy(after)
        for material in (before, after):
            pbr = material.get('pbrMetallicRoughness', {})
            for key in ('baseColorFactor', 'roughnessFactor', 'metallicFactor'):
                pbr.pop(key, None)
            if specular:
                material['extensions']['KHR_materials_specular'].pop('specularColorFactor', None)
        if before != after:
            raise ValueError('Unapproved material field changed, including emission')


def effective_checks(document, sources):
    rows = []
    for index, source in sources.items():
        material = document['materials'][index]
        pbr = material.get('pbrMetallicRoughness', {})
        rgb = pbr.get('baseColorFactor', [1, 1, 1, 1])[:3]
        rough, metal = pbr.get('roughnessFactor', 1), pbr.get('metallicFactor', 1)
        passed = np.allclose(rgb, source['rgbLinear'], atol=2e-7, rtol=0) and abs(rough-source['roughness']) <= 2e-7 and abs(metal-source['metallic']) <= 2e-7
        rows.append({'materialIndex': index, 'source': source, 'passed': bool(passed),
                     'actualLinearRgb': rgb, 'actualRoughness': rough, 'actualMetallic': metal,
                     'rawEmissionUntouched': material.get('emissiveFactor', [0, 0, 0]),
                     'emissionCalibrationVerified': False})
    return rows


def specular_candidate(document, sources):
    derived, rows = copy.deepcopy(document), []
    for index, source in sources.items():
        extension = derived['materials'][index].get('extensions', {}).get('KHR_materials_specular')
        if extension is None or extension.get('specularFactor', 1) != source['specularLevel'] or any(key in extension for key in ('specularTexture', 'specularColorTexture')):
            raise ValueError('Unexpected specular branch; raw factor must remain the proven .5')
        color = extension.get('specularColorFactor')
        if color is not None and color != [2, 2, 2]:
            raise ValueError('Unexpected existing specular color factor')
        extension['specularColorFactor'] = [2, 2, 2]
        mdl_f0, gltf_f0 = .08*source['specularLevel'], .04*2*extension['specularFactor']
        rows.append({'materialIndex': index, 'mdlF0': mdl_f0, 'gltfF0': gltf_f0,
                     'mdlF90': source['specularLevel'], 'gltfF90': extension['specularFactor'],
                     'branchEndpointValuesMatch': abs(mdl_f0-gltf_f0) < 1e-12,
                     'fullBSDFEquivalenceVerified': False})
    return derived, rows


def derive_partial_materials(usd_path, raw_path, directory):
    directory.mkdir(parents=True, exist_ok=True)
    defaults, mdl_hashes = locked_defaults()
    source_hash, raw_hash = artifact_digest(usd_path), artifact_digest(raw_path)
    document, binary = glb_document(raw_path)
    geometry = inspect_native_geometry(usd_path, document, binary)
    sources = source_by_index(usd_path, geometry, defaults)
    before = effective_checks(document, sources)
    derived, changes = repair_constants(document, sources)
    assert_preserved(document, derived, sources)
    rows = effective_checks(derived, sources)
    if not all(row['passed'] for row in rows):
        raise ValueError('Partial effective constant value mismatch')
    candidate, specular = specular_candidate(derived, sources)
    assert_preserved(document, candidate, sources, specular=True)
    for name, content in [('robot-preview-partial.glb', derived), ('robot-preview-specular-candidate.glb', candidate)]:
        write_glb(directory / name, content, binary)
        reread, output_binary = glb_document(directory / name)
        if reread != content or output_binary != binary:
            raise ValueError('Derived GLB did not preserve JSON values or binary block')
    if artifact_digest(usd_path) != source_hash or artifact_digest(raw_path) != raw_hash:
        raise ValueError('Original frozen USD/raw GLB changed')
    report = {'scope': 'partial CPU constant OmniPBR RGB/roughness/metallic; specular endpoint candidate only',
              'partialFieldsVerified': True, 'materialGatePassed': False, 'fullBSDFEquivalenceVerified': False,
              'emissionRepaired': False, 'emissionCalibrationVerified': False, 'mdlSources': mdl_hashes,
              'sourceUsd': {'path': str(usd_path), **source_hash}, 'rawGlb': {'path': str(raw_path), **raw_hash},
              'geometry': geometry, 'rawEffectiveValues': before, 'partialEffectiveValues': rows, 'changes': changes,
              'specularCandidate': {'source': SPECULAR_SOURCE, 'rows': specular, 'fullBSDFEquivalenceVerified': False},
              'binaryUnchanged': True, 'geometryAndBindingsUnchanged': True, 'sourceInputsUnchanged': True,
              'usedMaterialIndices': sorted(sources), 'globalMaterialCount': len(document['materials']),
              'globalDuplicateNames': {name: count for name, count in Counter(m.get('name') for m in document['materials']).items() if count > 1},
              'derivedArtifacts': {name: artifact_digest(directory / name) for name in
                                   ('robot-preview-partial.glb', 'robot-preview-specular-candidate.glb')}}
    write_json(directory / 'materials-partial.json', report)
    return report


def regressions(usd_path, raw_path, report, directory):
    document, binary = glb_document(raw_path)
    defaults, _ = locked_defaults()
    sources = source_by_index(usd_path, report['geometry'], defaults)
    derived, _ = glb_document(directory / 'robot-preview-partial.glb')
    repeated, changes = repair_constants(derived, sources)
    assert repeated == derived and changes == [], 'Already-correct values must be idempotent'
    black = [row for row in effective_checks(derived, sources) if row['source']['materialName'] == 'PlasticBlack']
    assert black and all(row['actualLinearRgb'] == [0, 0, 0] and row['actualRoughness'] == 0 for row in black)
    negatives = {}

    def reject(name, call, expected):
        try:
            call()
        except ValueError as error:
            assert expected in str(error), str(error)
            negatives[name] = {'rejected': True, 'message': str(error)}
        else:
            raise AssertionError(name + ' was accepted')

    unexpected = copy.deepcopy(derived)
    first_index = next(iter(sources))
    unexpected['materials'][first_index]['pbrMetallicRoughness']['roughnessFactor'] = .123456
    reject('unexpected-existing-value', lambda: repair_constants(unexpected, sources), 'Unexpected existing roughnessFactor')
    duplicates = copy.deepcopy(document)
    robot_index = report['geometry']['nodePaths']['/World/franka']
    children = duplicates['nodes'][robot_index]['children']
    duplicates['nodes'][children[1]]['name'] = duplicates['nodes'][children[0]]['name']
    reject('duplicate-full-node-name', lambda: inspect_native_geometry(usd_path, duplicates, binary), 'Duplicate full GLB node path')
    wrong = copy.deepcopy(document)
    row = report['geometry']['mapping'][0]
    wrong_index = next(i for i, material in enumerate(wrong['materials']) if material.get('name') != row['exportedMaterialName'])
    wrong['meshes'][row['glbMesh']]['primitives'][row['glbPrimitive']]['material'] = wrong_index
    reject('wrong-subset-binding', lambda: inspect_native_geometry(usd_path, wrong, binary), 'Subset material binding does not match')
    malformed = copy.deepcopy(document)
    primitive = malformed['meshes'][row['glbMesh']]['primitives'][row['glbPrimitive']]
    malformed['accessors'][primitive['attributes']['POSITION']]['count'] = 10**9
    reject('malformed-accessor', lambda: inspect_native_geometry(usd_path, malformed, binary), 'Malformed accessor range')

    def source_variant(kind):
        stage = Usd.Stage.CreateInMemory()
        material = UsdShade.Material.Define(stage, '/M')
        shader = UsdShade.Shader.Define(stage, '/M/Shader')
        shader.GetPrim().CreateAttribute('info:implementationSource', Sdf.ValueTypeNames.Token).Set('sourceAsset')
        shader.GetPrim().CreateAttribute('info:mdl:sourceAsset', Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(str(MDL_ROOT / 'OmniPBR.mdl')))
        shader.GetPrim().CreateAttribute('info:mdl:sourceAsset:subIdentifier', Sdf.ValueTypeNames.Token).Set('Unknown' if kind == 'unknown' else 'OmniPBR')
        shader.CreateOutput('surface', Sdf.ValueTypeNames.Token)
        material.CreateSurfaceOutput('mdl').ConnectToSource(shader.ConnectableAPI(), 'surface')
        if kind == 'connection':
            other = UsdShade.Shader.Define(stage, '/M/Connection')
            other.CreateOutput('rgb', Sdf.ValueTypeNames.Color3f)
            shader.CreateInput('diffuse_color_constant', Sdf.ValueTypeNames.Color3f).ConnectToSource(other.ConnectableAPI(), 'rgb')
        if kind == 'feature':
            shader.CreateInput('normalmap_texture', Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath('unexpected.png'))
        return effective_material(material, defaults)

    reject('unknown-shader', lambda: source_variant('unknown'), 'Unknown shader')
    reject('new-input-connection', lambda: source_variant('connection'), 'New input connection')
    reject('new-material-feature', lambda: source_variant('feature'), 'Unsupported new MDL input')
    unexpected_rgb = copy.deepcopy(derived)
    unexpected_rgb['materials'][first_index]['pbrMetallicRoughness']['baseColorFactor'] = [.314, .314, .314, 1]
    reject('unexpected-existing-rgb', lambda: repair_constants(unexpected_rgb, sources), 'Unexpected existing RGB')
    candidate, _ = glb_document(directory / 'robot-preview-specular-candidate.glb')
    again, _ = specular_candidate(candidate, sources)
    assert candidate == again, 'Specular candidate must also be idempotent'
    unexpected_spec = copy.deepcopy(candidate)
    unexpected_spec['materials'][first_index]['extensions']['KHR_materials_specular']['specularColorFactor'] = [3, 3, 3]
    reject('unexpected-specular-color', lambda: specular_candidate(unexpected_spec, sources), 'Unexpected existing specular color')
    result = {'scope': 'CPU-only geometry/constants regressions; no emission calibration or BSDF gate',
              'partialFieldsVerified': True, 'blackAndZeroRoughnessPreserved': True, 'alreadyCorrectIdempotent': True,
              'specularCandidateIdempotent': True, 'globalDuplicateMaterialNamesHandled': bool(report['globalDuplicateNames']),
              'negativeCount': len(negatives), 'negatives': negatives, 'materialGatePassed': False,
              'emissionRepaired': False, 'fullBSDFEquivalenceVerified': False}
    write_json(directory / 'regressions.json', result)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--usd', type=Path, required=True)
    parser.add_argument('--glb', type=Path, required=True)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--mdl-root', type=Path, required=True)
    args = parser.parse_args()
    MDL_ROOT = args.mdl_root.resolve(strict=True)
    directory = args.directory.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    (directory / 'probe_franka_materials.py').write_bytes(Path(__file__).read_bytes())
    try:
        if 'isaacsim' in sys.modules or any(name.startswith('omni.kit') for name in sys.modules):
            raise ValueError('Standalone diagnostic must not import or start Kit')
        report = derive_partial_materials(args.usd, args.glb, directory)
        tested = regressions(args.usd, args.glb, report, directory)
        write_json(directory / 'sources.json', {name: artifact_digest(directory / name) for name in ('probe_franka_materials.py',)})
        print(json.dumps({'scope': 'CPU partial only', 'partialFieldsVerified': report['partialFieldsVerified'],
                          'materialGatePassed': False, 'fullBSDFEquivalenceVerified': False,
                          'negativeCount': tested['negativeCount'], 'report': str(directory / 'materials-partial.json')}))
    except BaseException:
        import traceback
        write_json(directory / 'failure.json', {'scope': 'CPU partial only', 'partialFieldsVerified': False,
                   'materialGatePassed': False, 'fullBSDFEquivalenceVerified': False, 'failure': traceback.format_exc()})
        raise
