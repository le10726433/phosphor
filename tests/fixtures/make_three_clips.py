"""Generate the small deterministic embedded glTF animation fixture."""
import base64
import json
from pathlib import Path
import struct


def document():
    """Build a tetrahedron with three named rigid animation clips."""
    raw = bytearray()
    views, accessors = [], []

    def accessor(values, kind, width, component=5126):
        while len(raw) % 4: raw.append(0)
        start = len(raw)
        flat = [x for row in values for x in row]
        raw.extend(struct.pack('<' + ('f' if component == 5126 else 'H')*len(flat), *flat))
        views.append(dict(buffer=0, byteOffset=start, byteLength=len(raw)-start))
        accessors.append(dict(bufferView=len(views)-1, componentType=component, count=len(values), type=kind))
        if component == 5126:
            accessors[-1].update(min=[min(row[i] for row in values) for i in range(width)],
                                 max=[max(row[i] for row in values) for i in range(width)])
        return len(accessors)-1

    positions = accessor([[-.5, 0., -.5], [.5, 0., -.5], [0., 0., .5], [0., 1., 0.]], 'VEC3', 3)
    indices = accessor([[0], [1], [2], [0], [3], [1], [1], [3], [2], [2], [3], [0]], 'SCALAR', 1, 5123)
    animations = []
    for name, duration, path, values in (
            ('Spin', 1., 'rotation', [[0., 0., 0., 1.], [0., 1., 0., 0.]]),
            ('Bounce', .5, 'translation', [[0., 0., 0.], [0., 1., 0.]]),
            ('Sway', 2., 'rotation', [[0., 0., 0., 1.], [0., 0., .70710678, .70710678]])):
        times = accessor([[0.], [duration]], 'SCALAR', 1)
        output = accessor(values, 'VEC4' if path == 'rotation' else 'VEC3', len(values[0]))
        animations.append(dict(name=name, samplers=[dict(input=times, output=output, interpolation='LINEAR')],
                               channels=[dict(sampler=0, target=dict(node=0, path=path))]))
    return dict(asset=dict(version='2.0'), scene=0, scenes=[dict(nodes=[0])], nodes=[dict(mesh=0)],
                meshes=[dict(primitives=[dict(attributes=dict(POSITION=positions), indices=indices)])],
                animations=animations, accessors=accessors, bufferViews=views,
                buffers=[dict(byteLength=len(raw), uri='data:application/octet-stream;base64,' + base64.b64encode(raw).decode('ascii'))])


if __name__ == '__main__':
    Path(__file__).with_name('three_clips.gltf').write_text(json.dumps(document(), indent=2) + '\n', encoding='utf-8')
