"""Build historical scene fixtures without weakening the production version gates."""
from copy import deepcopy
from phosphor.storage.app_files import FREQUENCY_VERSION, HIDDEN_LINES_VERSION, HIDDEN_CHANGE_VERSION


def downgrade_settings(values):
    values = deepcopy(values)
    if values.pop('frequency_anchor', None) is not None:
        raise ValueError('A Frequency anchor cannot be represented before scene version 35.')
    drive = values.pop('drive', 'notes')
    frequency = values.pop('frequency', values.get('tone_frequency', 110.))
    if isinstance(frequency, dict):
        if frequency.get('expression') or frequency.get('points'):
            raise ValueError('A varying Frequency cannot be represented before scene version 35.')
        frequency = frequency['value']
    values['tone_frequency'] = frequency
    if drive == 'frequency': values['source'] = 'Single tone'
    return values


def downgrade(document, version):
    document = deepcopy(document)
    document['version'] = version
    if version < HIDDEN_CHANGE_VERSION:
        for shape in document['shapes']:
            if shape.pop('hidden_change', 'Instant') == 'Fade':
                raise ValueError('Fade cannot be represented before scene version 37.')
    if version < HIDDEN_LINES_VERSION:
        for shape in document['shapes']:
            if shape.pop('hidden_lines', False):
                raise ValueError('Hidden lines cannot be represented before scene version 36.')
            for model in (shape.get('model'), shape.get('parked', {}).get('model')):
                if not isinstance(model, dict): continue
                model.pop('occluder_vertices', None); model.pop('occluder_triangles', None)
                for clip in [model.get('animation'), *model.get('animations', [])]:
                    if isinstance(clip, dict): clip.pop('occluder', None)
    if version < FREQUENCY_VERSION:
        document['settings'] = downgrade_settings(document['settings'])
    return document


def downgrade_project(document, scene_version=None):
    document = deepcopy(document)
    for clip in document['clips']:
        scene = clip['scene']
        clip['scene'] = downgrade(scene, scene['version'] if scene_version is None else scene_version)
    return document
