"""Shared surface availability and local occluder geometry (no Qt)."""
from phosphor.engine.model_object import MODEL_OBJECT
from phosphor.engine.solids import FACED_SOLIDS, geometry, faces

NO_SURFACES = 'This object has no surfaces'
OLD_MODEL = 'Import the model again to hide its lines'


def has_surfaces(shape):
    return (shape.solid in FACED_SOLIDS or
            shape.solid == MODEL_OBJECT and shape.model is not None and shape.model.has_occluder)


def hides(shape):
    return shape.hidden_lines is True and has_surfaces(shape)


def unavailable_reason(shape):
    if has_surfaces(shape): return None
    return OLD_MODEL if shape.solid == MODEL_OBJECT else NO_SURFACES


def approximate(shape, scene_stack=(), names=()):
    from phosphor.engine.transforms import FOURIER, SUBDIVIDE, NOISE, DEFORM_NEEDS_SUBDIVIDE, active, uses_position
    from phosphor.engine.signal_engine import object_stack
    if uses_position(object_stack(shape), names) or uses_position(active(scene_stack)): return True
    if shape.stack_bypassed: return False
    subdivided = False
    for step in shape.transforms:
        if not step.enabled: continue
        if (step.kind == FOURIER or subdivided and step.kind in DEFORM_NEEDS_SUBDIVIDE or
                step.kind == NOISE and step.noise is not None and step.noise.rate == 'Wobble'): return True
        if step.kind == SUBDIVIDE: subdivided = True
    return False


def occluder_rest(shape):
    if not has_surfaces(shape): return None
    if shape.solid == MODEL_OBJECT:
        return shape.model.occluder_points, shape.model.occluder_faces
    return geometry(shape.solid)[0], faces(shape.solid)


def occluder_at(shape, seconds, tempo):
    result = occluder_rest(shape)
    if result is not None and shape.solid == MODEL_OBJECT and shape.model.animation is not None:
        return shape.model.animation.occluder.at(seconds, shape.animation, tempo), result[1]
    return result
