"""Qt-free dependency keys for the editor's route and stopped-audio caches."""
from dataclasses import fields, replace

from phosphor.engine.identity_cache import Identity


def route_warm_key(settings, mode, count):
    """Only inputs used by output_settings' route warm-up and redraw check."""
    return (Identity(settings.shapes), Identity(settings.scene_stack), settings.drawing_hz,
            settings.travel_mode, settings.travel_speed, mode, count)


def same_signal_project(before, after):
    """Compare changed projects cheaply, ignoring only clip scene colour.

    Identity short-circuits unchanged projects and clips. Replaced clips compare
    with the old colour restored, retaining every other saved/runtime input.
    """
    if before is after: return True
    if len(before.clips) != len(after.clips): return False
    for field in fields(before):
        if field.name == 'clips': continue
        a, b = getattr(before, field.name), getattr(after, field.name)
        if a is not b and a != b: return False
    for a, b in zip(before.clips, after.clips):
        if a is b: continue
        settings = replace(b.settings, colour=a.settings.colour)
        if a != replace(b, settings=settings): return False
    return True
