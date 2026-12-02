"""Restore USD PreviewSurface opacity after Blender's transmission conversion.

This is a renderer adapter, not a material redesign: numeric opacity becomes
surface alpha, and UVTexture alpha retains its authored scale and bias.
"""
from pathlib import Path


def preview_opacity_facts(stage):
    from pxr import UsdShade

    facts = {}
    for prim in stage.Traverse():
        if not prim.IsA(UsdShade.Material):
            continue
        material = UsdShade.Material(prim)
        source = material.ComputeSurfaceSource()
        if not source or not source[0]:
            continue
        shader = source[0]
        if shader.GetIdAttr().Get() != 'UsdPreviewSurface':
            continue
        opacity = shader.GetInput('opacity')
        value = opacity.Get() if opacity else None
        item = {'value': float(value) if value is not None else 1.0}
        if opacity and opacity.HasConnectedSource():
            node, output, _ = opacity.GetConnectedSource()
            texture = UsdShade.Shader(node.GetPrim())
            if texture.GetIdAttr().Get() != 'UsdUVTexture' or output != 'a':
                raise ValueError('Unsupported USD opacity connection: ' + str(opacity))
            asset = texture.GetInput('file').Get()
            scale = texture.GetInput('scale').Get()
            bias = texture.GetInput('bias').Get()
            item['texture'] = {
                'file': asset.resolvedPath or asset.path,
                'scale': float(scale[3]) if scale is not None else 1.0,
                'bias': float(bias[3]) if bias is not None else 0.0,
            }
        name = prim.GetName()
        if name in facts and facts[name] != item:
            raise ValueError('Ambiguous imported material opacity: ' + name)
        facts[name] = item
    return facts


def restore_preview_opacity(bpy, facts):
    report = {'numeric': 0, 'textured': 0, 'transparent_materials': []}
    for material in bpy.data.materials:
        if not material.use_nodes:
            continue
        spec = facts.get(material.name) or facts.get(material.name.split('.')[0])
        if spec is None:
            continue
        nodes, links = material.node_tree.nodes, material.node_tree.links
        for node in nodes:
            if node.type != 'BSDF_PRINCIPLED':
                continue
            alpha = node.inputs['Alpha']
            transmission = node.inputs['Transmission Weight']
            for socket in (alpha, transmission):
                for link in list(socket.links):
                    links.remove(link)
            transmission.default_value = 0
            if 'Weight' in node.inputs and not node.inputs['Weight'].is_linked:
                node.inputs['Weight'].default_value = 1
            if 'texture' not in spec:
                alpha.default_value = spec['value']
                report['numeric'] += 1
            else:
                texture = spec['texture']
                candidates = [n for n in nodes if n.type == 'TEX_IMAGE' and n.image
                              and Path(bpy.path.abspath(n.image.filepath)).name == Path(texture['file']).name]
                if len(candidates) != 1:
                    raise ValueError('Cannot uniquely bind USD opacity texture: ' + material.name)
                socket = candidates[0].outputs['Alpha']
                if texture['scale'] != 1 or texture['bias'] != 0:
                    math = nodes.new('ShaderNodeMath')
                    math.name = 'Authored USD opacity scale and bias'
                    math.operation = 'MULTIPLY_ADD'
                    links.new(socket, math.inputs[0])
                    math.inputs[1].default_value = texture['scale']
                    math.inputs[2].default_value = texture['bias']
                    socket = math.outputs[0]
                links.new(socket, alpha)
                report['textured'] += 1
            if 'texture' in spec or spec['value'] < 1:
                report['transparent_materials'].append(material.name)
    return report
