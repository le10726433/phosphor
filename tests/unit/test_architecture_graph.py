"""Headless architecture graph parsing, rendering and marker preservation."""
import ast
from contextlib import redirect_stdout, redirect_stderr
import io
from pathlib import Path
import tempfile
import unittest

from tools import architecture_graph as ag


class ArchitectureGraphTests(unittest.TestCase):
    def test_parser_resolves_imports(self):
        source = '''
import phosphor.engine.a
import phosphor.engine.a.attribute
from phosphor.engine import b
from . import c
from ..engine import b
from .a import func
from . import source
import nonexistent.module
import phosphor.engine.missing
if TYPE_CHECKING:
    from . import skipped
if typing.TYPE_CHECKING:
    import PySide6.QtWidgets
def work():
    from . import lazy
from PySide6.QtCore import Qt
'''
        known = {'phosphor', 'phosphor.engine', *(f'phosphor.engine.{n}' for n in
                                                 ('a', 'b', 'c', 'lazy', 'skipped', 'source'))}
        edges, qt = ag.module_imports(ast.parse(source), 'phosphor.engine.source', False, known)
        self.assertEqual(edges, {f'phosphor.engine.{n}': n != 'lazy' for n in ('a', 'b', 'c', 'lazy')})
        self.assertTrue(qt)
        edges, qt = ag.module_imports('if TYPE_CHECKING:\n    import PySide6\n',
                                      'phosphor.engine', True, known)
        self.assertEqual(edges, {})
        self.assertFalse(qt)
        edges, _ = ag.module_imports('from . import a', 'phosphor.engine', True, known)
        self.assertEqual(edges, {'phosphor.engine.a': True})

    def test_eager_wins(self):
        for source in ('def f():\n    import phosphor.a\nimport phosphor.a',
                       'import phosphor.a\ndef f():\n    import phosphor.a'):
            edges, _ = ag.module_imports(source, 'phosphor.b', False, {'phosphor.a', 'phosphor.b'})
            self.assertEqual(edges, {'phosphor.a': True})

    def make_tree(self, root):
        files = {
            'phosphor/__init__.py': '', 'phosphor/engine/__init__.py': '',
            'phosphor/engine/a.py': 'from . import b\n', 'phosphor/engine/b.py': '',
            'phosphor/editor/__init__.py': '',
            'phosphor/editor/w.py': 'import PySide6\nimport phosphor.engine.a\n',
            'app.py': 'import phosphor.editor.w\n',
        }
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('w', encoding='utf-8', newline='') as stream:
                stream.write(text)
        docs = root / 'docs'
        docs.mkdir()
        names = ag.render_blocks(ag.parse_tree(root))
        text = 'Handwritten\n' + ''.join(self.marker(name, '\nold\n') for name in names) + 'End\n'
        with (docs / 'graph.md').open('w', encoding='utf-8', newline='') as stream:
            stream.write(text.replace('\n', '\r\n'))
        return docs

    @staticmethod
    def marker(name, content):
        return f'<!-- architecture-graph:begin {name} -->{content}<!-- architecture-graph:end {name} -->\n'

    def run_main(self, root, docs, *flags):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return ag.main(['--source', str(root), '--docs', str(docs), *flags])

    def test_replace_blocks(self):
        original = 'Before\n' + self.marker('a', '\nold\n') + 'Between\n' + self.marker('b', '\nsame\n')
        new, changed, unknown = ag.replace_blocks(original, {'a': '\nnew\n', 'b': '\nsame\n'})
        self.assertEqual(new, original.replace('\nold\n', '\nnew\n'))
        self.assertEqual(changed, ['a'])
        self.assertEqual(unknown, [])
        self.assertEqual(ag.replace_blocks(original, {})[2], ['a', 'b'])
        for text in ('<!-- architecture-graph:begin a -->', self.marker('a', '\n').replace('end a', 'end b')):
            with self.assertRaises(ValueError):
                ag.replace_blocks(text, {})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = self.make_tree(root)
            self.assertEqual(self.run_main(root, docs), 0)
            raw = (docs / 'graph.md').read_bytes()
            self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
            self.assertTrue(raw.startswith(b'Handwritten\r\n'))
            self.assertTrue(raw.endswith(b'End\r\n'))
            self.assertEqual(self.run_main(root, docs, '--check'), 0)

    def test_check_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = self.make_tree(root)
            page = docs / 'graph.md'
            before = page.read_bytes()
            self.assertEqual(self.run_main(root, docs, '--check'), 1)
            self.assertEqual(page.read_bytes(), before)
            self.assertEqual(self.run_main(root, docs), 0)
            self.assertEqual(self.run_main(root, docs, '--check'), 0)
            blocks = ag.render_blocks(ag.parse_tree(root))
            text = ''.join(self.marker(n, value) for n, value in blocks.items() if n != 'package:editor')
            with page.open('w', encoding='utf-8', newline='') as stream:
                stream.write(text)
            self.assertEqual(self.run_main(root, docs, '--check'), 1)
            self.assertEqual(self.run_main(root, docs, '--check', '--package', 'engine'), 0)
            with page.open('a', encoding='utf-8', newline='') as stream:
                stream.write(self.marker('package:gone', '\n'))
            before = page.read_bytes()
            self.assertEqual(self.run_main(root, docs), 2)
            self.assertEqual(page.read_bytes(), before)

    def test_grouping(self):
        names = ['trace_a', 'trace_b', 'x']
        graph = ag.Graph({f'phosphor.engine.{n}': ag.ModuleInfo('engine') for n in names},
                         {('phosphor.engine.trace_a', 'phosphor.engine.x'): False,
                          ('phosphor.engine.trace_b', 'phosphor.engine.x'): True})
        block = ag.render_blocks(graph, max_nodes=2)['package:engine']
        self.assertIn('["trace_* (2)"]', block)
        self.assertNotIn('["trace_a"]', block)
        self.assertIn('grouped by prefix: yes.', block)
        self.assertIn('`trace_a`, `trace_b`', block)
        self.assertEqual(block.count(' --> '), 1)
        self.assertNotIn(' -.-> ', block)
        graph.modules['phosphor.engine.trace'] = ag.ModuleInfo('engine', True)
        self.assertIn('["trace* (3)"]', ag.render_blocks(graph, 2)['package:engine'])

    def test_package_init_with_code_is_a_node(self):
        """raytrace/__init__ probes wgpu at import, so importing the package is a real edge;
        a docstring-only __init__ is neither a node nor an edge target."""
        files = {'phosphor/__init__.py': 'import sys\n', 'phosphor/engine/__init__.py': '"""Engine."""\n',
                 'phosphor/engine/a.py': '', 'phosphor/editor/__init__.py': '"""Editor."""\n',
                 'phosphor/editor/d.py': 'from phosphor.raytrace import AVAILABLE\nfrom phosphor import engine\n',
                 'phosphor/raytrace/__init__.py': 'try:\n    import wgpu\n    AVAILABLE = True\n'
                                                  'except ImportError:\n    AVAILABLE = False\n'}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding='utf-8')
            graph = ag.parse_tree(root)
        self.assertIn('phosphor.raytrace', graph.modules)
        self.assertNotIn('phosphor.engine', graph.modules)
        self.assertEqual(graph.edges, {('phosphor.editor.d', 'phosphor.raytrace'): True})

    def test_real_tree_has_no_qt_in_engine(self):
        root = Path(__file__).resolve().parents[2]
        graph = ag.parse_tree(root)
        self.assertTrue(any(info.package == 'engine' for info in graph.modules.values()))
        self.assertFalse(any(info.uses_qt for info in graph.modules.values() if info.package == 'engine'))
        overview = ag.render_blocks(graph)['overview']
        for path in sorted((root / 'phosphor').iterdir()):
            if path.is_dir() and path.name != '__pycache__' and any(path.rglob('*.py')):
                self.assertIn(path.name + '<br/>', overview)


if __name__ == '__main__':
    unittest.main()
