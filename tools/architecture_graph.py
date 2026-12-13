"""Generate architecture diagrams from source without loading application dependencies.

python tools/architecture_graph.py                 # rewrite docs/architecture/*.md markers
python tools/architecture_graph.py --check         # report stale or missing blocks
python tools/architecture_graph.py --package engine
python tools/architecture_graph.py --print [--package engine]
Use --source DIR, --docs DIR and --max-nodes N to override the defaults.
"""
import argparse
import ast
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys


APP_ROOT = Path(__file__).resolve().parents[1]
MARKER = re.compile(r'<!-- architecture-graph:(begin|end) ([^\s]+) -->')


@dataclass
class ModuleInfo:
    package: str
    uses_qt: bool = False


@dataclass
class Graph:
    modules: dict[str, ModuleInfo] = field(default_factory=dict)
    edges: dict[tuple[str, str], bool] = field(default_factory=dict)
    entries: dict[str, set[str]] = field(default_factory=dict)


def module_imports(tree, module_name, is_package, known_modules, hidden=None):
    """Resolve source imports and record eager edges and Qt usage.

    hidden: targets left out (default: every package __init__)."""
    known = set(known_modules)
    packages = {name.rpartition('.')[0] for name in known if '.' in name} if hidden is None else set(hidden)
    edges = {}
    uses_qt = False
    context = module_name.split('.') if is_package else module_name.split('.')[:-1]

    def record(target, lazy):
        if target in known and target not in packages and target != module_name:
            edges[target] = edges.get(target, False) or not lazy

    def visit(node, lazy=False):
        nonlocal uses_qt
        if isinstance(node, ast.If) and (
            isinstance(node.test, ast.Name) and node.test.id == 'TYPE_CHECKING'
            or isinstance(node.test, ast.Attribute) and node.test.attr == 'TYPE_CHECKING'
        ):
            for child in node.orelse:
                visit(child, lazy)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                uses_qt |= alias.name.split('.')[0] == 'PySide6'
                parts = alias.name.split('.')
                while parts and '.'.join(parts) not in known:
                    parts.pop()
                record('.'.join(parts), lazy)
        elif isinstance(node, ast.ImportFrom):
            uses_qt |= not node.level and (node.module or '').split('.')[0] == 'PySide6'
            if node.level:
                if node.level > len(context):
                    return
                base = context[:len(context) - node.level + 1]
                base += node.module.split('.') if node.module else []
                parent = '.'.join(base)
            else:
                parent = node.module or ''
            for alias in node.names:
                candidate = parent + '.' + alias.name
                record(candidate if candidate in known else parent, lazy)
        # Defaults and decorators execute outside the function body.
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            body = node.body if isinstance(node.body, list) else [node.body]
            for name, value in ast.iter_fields(node):
                if name == 'body':
                    continue
                for child in value if isinstance(value, list) else [value]:
                    if isinstance(child, ast.AST):
                        visit(child, lazy)
            for child in body:
                visit(child, True)
        else:
            for child in ast.iter_child_nodes(node):
                visit(child, lazy)

    visit(ast.parse(tree) if isinstance(tree, str) else tree)
    return dict(sorted(edges.items())), bool(uses_qt)


def parse_tree(source_root):
    """Read all package modules and the two overview entry points."""
    root = Path(source_root)
    paths = {}
    initializers = set()
    for path in sorted((root / 'phosphor').rglob('*.py')):
        if '__pycache__' in path.parts:
            continue
        parts = list(path.relative_to(root).with_suffix('').parts)
        if parts[-1] == '__init__':
            parts.pop()
            initializers.add('.'.join(parts))
        paths['.'.join(parts)] = path
    graph = Graph()
    trees = {name: ast.parse(path.read_text(encoding='utf-8')) for name, path in paths.items()}
    # A package __init__ that holds only a docstring is not a dependency; one with code is
    # (raytrace/__init__ probes wgpu at import). The root phosphor/__init__ only sets up the
    # dependency folders, so edges to it are always left out.
    hidden = {'phosphor'} | {name for name in initializers if all(
        isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) for node in trees[name].body)}
    for name, path in sorted(paths.items()):
        imports, qt = module_imports(trees[name], name, name in initializers, paths, hidden)
        package = name.split('.')[1] if '.' in name else 'phosphor'
        if name in hidden and name != 'phosphor':
            continue  # A docstring-only __init__ is not drawn.
        graph.modules[name] = ModuleInfo(package, qt)
        for target, eager in imports.items():
            if target not in hidden:
                graph.edges[name, target] = eager
    for label in ('app.py', 'tools/packaged_entry.py'):
        path = root / label
        imports = {}
        if path.exists():
            imports, _ = module_imports(path.read_text(encoding='utf-8'), path.stem, False, paths, hidden)
        graph.entries[label] = {
            graph.modules[target].package for target in imports if target not in hidden
            and graph.modules[target].package != 'phosphor'
        }
    return graph


def _id(value):
    return 'n_' + re.sub(r'[^a-zA-Z0-9_]', '_', value)


def _short(module, package):
    if module == 'phosphor.' + package:
        return '__init__'
    return module.removeprefix('phosphor.' + package + '.')


def _diagram(lines):
    return '\n```mermaid\nflowchart LR\n' + '\n'.join('    ' + line for line in lines) + '\n```\n'


def _arrow(eager):
    return '-->' if eager else '-.->'


def render_blocks(graph, max_nodes=40):
    """Render deterministic overview, package diagrams and outgoing edge tables."""
    packages = sorted({info.package for info in graph.modules.values()} - {'phosphor'})
    styles = ['classDef qt fill:#e8f5e9,stroke:#388e3c', 'classDef noqt fill:#eceff1,stroke:#607d8b']
    lines = []
    for package in packages:
        members = [info for info in graph.modules.values() if info.package == package]
        qt = sum(info.uses_qt for info in members)
        label = f'{package}<br/>{len(members)} modules' + (f'<br/>Qt in {qt}' if qt else '')
        lines += [f'{_id(package)}["{label}"]', f'class {_id(package)} {"qt" if qt else "noqt"}']
    overview_edges = defaultdict(list)
    for (src, dst), eager in sorted(graph.edges.items()):
        a, b = graph.modules[src].package, graph.modules[dst].package
        if a != b and a in packages and b in packages:
            overview_edges[a, b].append(eager)
    for (src, dst), eager in sorted(overview_edges.items()):
        lines.append(f'{_id(src)} {_arrow(any(eager))}|"{len(eager)}"| {_id(dst)}')
    for label, targets in sorted(graph.entries.items()):
        lines.append(f'{_id("entry_" + label)}(["{label}"])')
        for package in sorted(targets):
            lines.append(f'{_id("entry_" + label)} --> {_id(package)}')
    blocks = {'overview': _diagram(lines + styles)}
    for package in packages:
        members = sorted(name for name, info in graph.modules.items() if info.package == package)
        grouped = len(members) > max_nodes
        prefixes = defaultdict(list)
        for name in members:
            prefixes[_short(name, package).split('_')[0]].append(name)
        groups = {prefix: names for prefix, names in sorted(prefixes.items()) if grouped and len(names) > 1}
        nodes = {name: name for name in members}
        labels = {name: _short(name, package) for name in members}
        for prefix, names in groups.items():
            key = 'group:' + prefix
            labels[key] = f'{prefix}{"" if any(_short(n, package) == prefix for n in names) else "_"}* ({len(names)})'
            for name in names:
                nodes[name] = key
        node_ids = {key: _id(package + '_' + ('group_' if key.startswith('group:') else 'module_') + key)
                    for key in sorted(set(nodes.values()))}
        lines = [f'{node_ids[key]}["{labels[key]}"]' for key in sorted(node_ids)]
        for key in sorted(node_ids):
            if any(graph.modules[name].uses_qt for name in members if nodes[name] == key):
                lines.append(f'class {node_ids[key]} qt')
        internal = {(src, dst): eager for (src, dst), eager in sorted(graph.edges.items())
                    if src in nodes and dst in nodes}
        collapsed = {}
        for (src, dst), eager in internal.items():
            pair = nodes[src], nodes[dst]
            if pair[0] != pair[1]:
                collapsed[pair] = collapsed.get(pair, False) or eager
        for (src, dst), eager in sorted(collapsed.items()):
            lines.append(f'{node_ids[src]} {_arrow(eager)} {node_ids[dst]}')
        content = _diagram(lines + styles[:1])
        content += (f'\n{len(members)} modules, {len(internal)} internal imports '
                    f'({sum(not eager for eager in internal.values())} lazy), '
                    f'grouped by prefix: {"yes" if grouped else "no"}.\n')
        for prefix, names in groups.items():
            label = labels[nodes[names[0]]]
            content += f'\n- `{label}`: ' + ', '.join(f'`{_short(n, package)}`' for n in names) + '\n'
        blocks['package:' + package] = content
        outgoing = defaultdict(list)
        for (src, dst), eager in sorted(graph.edges.items()):
            target_package = graph.modules[dst].package
            if graph.modules[src].package == package and target_package != package:
                target = f'`{_short(dst, target_package)}`' + ('' if eager else ' (lazy)')
                outgoing[src, target_package].append(target)
        table = '\n| From module | To package | Imported modules |\n| --- | --- | --- |\n'
        for (src, target_package), targets in sorted(outgoing.items()):
            table += f'| `{_short(src, package)}` | {target_package} | {", ".join(targets)} |\n'
        blocks['edges:' + package] = table if outgoing else '\nNo imports from other phosphor packages.\n'
    return dict(sorted(blocks.items()))


def replace_blocks(text, blocks):
    """Replace paired marker interiors, leaving all surrounding text intact."""
    pieces, changed, unknown = [], [], []
    cursor = 0
    pending = None
    newline = '\r\n' if '\r\n' in text else '\n'
    for match in MARKER.finditer(text):
        kind, name = match.groups()
        if kind == 'begin':
            if pending:
                raise ValueError(f'unpaired marker {pending.group(2)}')
            pending = match
        else:
            if pending is None or pending.group(2) != name:
                raise ValueError(f'unpaired marker {name}')
            pieces.append(text[cursor:pending.end()])
            old = text[pending.end():match.start()]
            if name in blocks:
                new = blocks[name].replace('\r\n', '\n').replace('\n', newline)
                if old != new:
                    changed.append(name)
            else:
                unknown.append(name)
                new = old
            pieces.append(new)
            cursor = match.start()
            pending = None
    if pending:
        raise ValueError(f'unpaired marker {pending.group(2)}')
    pieces.append(text[cursor:])
    return ''.join(pieces), changed, unknown


def main(argv=None):
    """Generate, check or print architecture blocks."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--print', dest='print_blocks', action='store_true')
    parser.add_argument('--package')
    parser.add_argument('--source', type=Path, default=APP_ROOT)
    parser.add_argument('--docs', type=Path, default=APP_ROOT / 'docs/architecture')
    parser.add_argument('--max-nodes', type=int, default=40)
    args = parser.parse_args(argv)
    if args.max_nodes < 1:
        parser.error('--max-nodes must be positive')
    try:
        blocks = render_blocks(parse_tree(args.source), args.max_nodes)
        if args.package and 'package:' + args.package not in blocks:
            raise ValueError(f'unknown package {args.package}')
        selected = {name: value for name, value in blocks.items() if not args.package
                    or name in ('package:' + args.package, 'edges:' + args.package)}
        if args.print_blocks:
            for name, value in selected.items():
                print(f'<!-- architecture-graph:begin {name} -->{value}'
                      f'<!-- architecture-graph:end {name} -->')
            return 0
        updates, present, stale = [], set(), []
        count = 0
        for path in sorted(args.docs.glob('*.md')):
            with path.open(encoding='utf-8', newline='') as stream:
                text = stream.read()
            try:
                _, _, unknown = replace_blocks(text, blocks)
                if unknown:
                    raise ValueError('unknown marker ' + ', '.join(sorted(set(unknown))))
                new, changed, _ = replace_blocks(text, selected)
            except ValueError as error:
                raise ValueError(f'{path}: {error}') from error
            names = [m.group(2) for m in MARKER.finditer(text) if m.group(1) == 'begin'
                     and m.group(2) in selected]
            present.update(names)
            count += len(names)
            stale.extend(f'{path}: stale block {name}' for name in changed)
            if changed:
                updates.append((path, new, len(changed)))
        required = {name for name in selected if name == 'overview' or name.startswith('package:')}
        stale.extend(f'missing block {name}: add the markers' for name in sorted(required - present))
        if args.check:
            if stale:
                print('\n'.join(stale))
                return 1
            print(f'architecture graph: {count} blocks up to date')
        else:
            for path, new, _ in updates:
                with path.open('w', encoding='utf-8', newline='') as stream:
                    stream.write(new)
            print(f'architecture graph: updated {sum(n for _, _, n in updates)} of {count} blocks')
            for line in stale:
                if line.startswith('missing block'): print(line)
        return 0
    except (OSError, ValueError, SyntaxError) as error:
        print(f'architecture graph: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
