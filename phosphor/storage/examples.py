"""Bundled projects, opened by the editor as untitled copies."""
from pathlib import Path

from phosphor.storage.app_paths import ASSETS_DIR

EXAMPLES_DIR = ASSETS_DIR/'examples'
EXAMPLES = (('spinning-cube', 'Spinning cube melody'),
            ('lissajous-chords', 'Lissajous chords'),
            ('phosphor-text', 'Text with automation'),
            ('two-scenes', 'Two scenes'))


def examples() -> list[tuple[str, Path]]:
    return [(title, path) for slug, title in EXAMPLES
            if (path := EXAMPLES_DIR/f'{slug}.project.json').is_file()]
