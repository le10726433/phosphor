"""The second sanctioned evaluator; a security boundary for untrusted Script paths.

An op is a guarded operation, or a statement charged at function entry / loop
iteration. Entry costs include the call / iteration and both branches of Ifs;
nested loop bodies are charged separately on each of their own iterations.
Container checks charge one additional op per eight items; reductions and
interpolation charge their input reads against the element budget.
Remainder, floor division and waveform helpers cost eight units per element,
as do transcendental functions; powers cost sixteen.
"""
import ast
from collections import OrderedDict
from dataclasses import dataclass, replace
from functools import lru_cache
import math
import io
import threading
import time
import tokenize

import numpy as np
from phosphor.engine import function_plot as fp
from phosphor.engine import recurrence
from phosphor.engine.automation import gain_at
from phosphor.engine.automation import validate_points
from phosphor.engine.tempo_map import BeatClock, TempoMap

SCRIPT_OBJECT = 'Script'
MAX_SOURCE = 16_000
MAX_LINES = 400
MAX_NODES = 4_000
MAX_DEPTH = 40
MAX_FUNCTIONS = 32
MAX_PARAMETERS = 8
MAX_ITEMS = 256
MAX_ARRAY = 65_536
# A script at both limits must stay well inside one 10 ms playback block at pose rates up to 240 Hz (up to
# 3 poses a block). Measured on the Windows reference machine (December 13, 2026, bench_performance
# --only script): one counted operation costs about 1.18 us and one unit of array work about 2.3 ns at worst
# (plain adds; sin and ** cost less per unit with their weights), so these limits cost at most about 1.4 ms
# a pose, 4.2 ms for three. Retune tests/fixtures/script_limits.py when they change.
MAX_OPS = 800
MAX_ELEMENTS = 200_000   # Units of array work: elements times the operation's weight below.
# Per-element weights: transcendental functions cost several times an add; ** most of all.
HEAVY = frozenset(('sin', 'cos', 'tan', 'asin', 'acos', 'atan', 'atan2', 'sinh', 'cosh', 'tanh', 'asinh',
                   'acosh', 'atanh', 'exp', 'log', 'log2', 'log10', 'hypot', 'fmod', 'interp',
                   'square', 'saw', 'tri'))
HEAVY_WEIGHT = 8
POWER_WEIGHT = 16
DETAIL_RANGE = (2, 4096)
DEFAULT_DETAIL = 256
RESERVED_STATE = ('frame', 'state')
DEFAULT_SOURCE = 'def x(s, t, p):\n    return sin(tau*s*3+t)\ndef y(s, t, p):\n    return sin(tau*s*2)\n'
_ARITY = dict(fp.ARITY, array=1, linspace=3, zeros=1, where=3, cumsum=1,
              diff=1, sum=1, mean=1, interp=3, len=1)
LISSAJOUS = '''# Lissajous figure: two sine waves at a ratio.
a = var(3, 1, 12)
b = var(2, 1, 12)
phase = var(1.5708, 0, 6.2832)

def x(s, t, p):
    return 0.8 * sin(a * tau * s + phase)

def y(s, t, p):
    return 0.8 * sin(b * tau * s)
'''
ROSE = '''# A rose: petals around a circle; turn spins it with time.
petals = var(5, 1, 12)
turn = var(0.1, -2, 2)

def r(s):
    return 0.85 * cos(petals * tau * s)

def x(s, t, p):
    return r(s) * cos(tau * (s + turn * t))

def y(s, t, p):
    return r(s) * sin(tau * (s + turn * t))
'''
SPIRAL = '''# A spiral built in a loop: three ripples added to its radius.
turns = var(6, 1, 20)
ripple = var(0.05, 0, 0.3)

def radius(s):
    r = 0.9 * s
    for k in range(3):
        r = r + ripple * sin((k + 2) * turns * tau * s) / (k + 1)
    return r

def x(s, t, p):
    return radius(s) * cos(turns * tau * s)

def y(s, t, p):
    return radius(s) * sin(turns * tau * s)
'''
TEMPLATES = (('Lissajous', LISSAJOUS, 256), ('Rose', ROSE, 512), ('Spiral (loop)', SPIRAL, 1024))


def template_script(name):
    source, detail = next((source, detail) for title, source, detail in TEMPLATES if title == name)
    return ScriptCode(source, detail, synced_variables(source, ()))


_BINARY = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply,
           ast.Div: np.divide, ast.FloorDiv: np.floor_divide, ast.Mod: np.remainder,
           ast.Pow: np.power}
_COMPARE = {ast.Eq: np.equal, ast.NotEq: np.not_equal, ast.Lt: np.less,
            ast.LtE: np.less_equal, ast.Gt: np.greater, ast.GtE: np.greater_equal}
_OPS = {k.__name__: v for k, v in {**_BINARY, **_COMPARE}.items()}
_OP_LABELS = dict(Add='+', Sub='-', Mult='*', Div='/', FloorDiv='//', Mod='%', Pow='**',
                  Eq='==', NotEq='!=', Lt='<', LtE='<=', Gt='>', GtE='>=',
                  _neg='-', _pos='+', _not='not', _and='and', _or='or', _where='if-else')


class ScriptError(ValueError):
    def __init__(self, message, line=None):
        self.line = line
        super().__init__(message)


def reserved_names():
    return frozenset((*RESERVED_STATE, 'var', 'range', *_ARITY, *fp.CONSTANTS))


def renamed_source(source, old, new):
    """Rename variable NAME tokens, preserving comments, strings and spacing."""
    try:
        check_script(source)
        lines = io.StringIO(source).readlines()
        offsets = [0]
        for line in lines: offsets.append(offsets[-1] + len(line))
        edits = [(offsets[token.start[0]-1] + token.start[1],
                  offsets[token.end[0]-1] + token.end[1])
                 for token in tokenize.generate_tokens(io.StringIO(source).readline)
                 if token.type == tokenize.NAME and token.string == old]
        for start, end in reversed(edits): source = source[:start] + new + source[end:]
        check_script(source)
        return source
    except ScriptError: raise
    except Exception as exc: raise ScriptError(str(exc)) from None


def _fail(message, node=None):
    line = getattr(node, 'lineno', None)
    raise ScriptError(f'line {line}: {message}' if line else message, line)


@dataclass(frozen=True)
class CheckedScript:
    code: object
    declarations: tuple
    functions: tuple
    has_z: bool
    constants: tuple


def _name(name, node):
    if name in RESERVED_STATE:
        _fail('frame and state are not available yet (state between frames comes later)', node)
    if name.startswith('_'): _fail('private names are not allowed', node)


def check_script(source):
    """Check and compile without executing any script code."""
    try:
        return _check(source)
    except ScriptError:
        raise
    except (SyntaxError, ValueError, RecursionError, MemoryError, OverflowError) as exc:
        raise ScriptError('Script could not be checked: ' + str(exc), getattr(exc, 'lineno', None)) from None
    except Exception:
        raise ScriptError('Script could not be checked.') from None


def _check(source):
    if not isinstance(source, str): _fail('source must be text')
    if len(source) > MAX_SOURCE: _fail('source exceeds 16,000 characters')
    if len(source.splitlines()) > MAX_LINES: _fail('source exceeds 400 lines')
    tree = ast.parse(source, mode='exec')
    stack, nodes = [(tree, None, 0)], []
    while stack:
        node, parent, depth = stack.pop()
        nodes.append((node, parent))
        if len(nodes) > MAX_NODES: _fail('more than 4,000 AST nodes', node)
        if depth > MAX_DEPTH: _fail('AST nesting exceeds 40', node)
        stack.extend((child, node, depth+1) for child in ast.iter_child_nodes(node))
    parents = {id(node): parent for node, parent in nodes}
    string_keys = {id(key) for node, _ in nodes if isinstance(node, ast.Dict) for key in node.keys}
    allowed = (ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.Assign,
               ast.AugAssign, ast.If, ast.For, ast.BinOp, ast.UnaryOp, ast.BoolOp,
               ast.Compare, ast.IfExp, ast.Subscript, ast.Slice, ast.Tuple, ast.List,
               ast.Dict, ast.Name, ast.Constant, ast.Call, ast.Load, ast.Store,
               ast.UAdd, ast.USub, ast.Not, ast.And, ast.Or, *_BINARY, *_COMPARE)
    for node, parent in nodes:
        if type(node) not in allowed: _fail(type(node).__name__ + ' is not allowed', node)
        if isinstance(node, ast.BoolOp) and len(node.values) > 16:
            _fail('BoolOp has at most 16 values', node)
        if isinstance(node, ast.Compare) and len(node.comparators) > 16:
            _fail('Compare has at most 16 comparators', node)
        # Do this on the parsed integer, before var declarations convert anything.
        if isinstance(node, ast.Constant) and type(node.value) is int and abs(node.value) >= 2**63:
            _fail('integer literal exceeds int64', node)
        if isinstance(node, ast.Name): _name(node.id, node)
        if isinstance(node, ast.arg): _name(node.arg, node)
        if isinstance(node, ast.FunctionDef): _name(node.name, node)
    funcs = {}
    declarations = []
    declared_names = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name in funcs: _fail('duplicate function', node)
            if node.name in _ARITY or node.name in fp.CONSTANTS or node.name in ('var', 'range'):
                _fail('function name is reserved', node)
            funcs[node.name] = node
        elif not isinstance(node, ast.Assign): _fail(type(node).__name__ + ' is not allowed at module level', node)
    if len(funcs) > MAX_FUNCTIONS: _fail('more than 32 functions')
    reserved = set(funcs) | set(_ARITY) | set(fp.CONSTANTS) | fp.RESERVED | {'var', 'range'}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef): continue
        if (len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name)
                or not isinstance(node.value, ast.Call) or not isinstance(node.value.func, ast.Name)
                or node.value.func.id != 'var' or node.value.keywords or len(node.value.args) != 3):
            _fail('module assignments must declare var(default, low, high)', node)
        name = node.targets[0].id
        try: fp.validate_variable_name(name)
        except ValueError as exc: _fail(str(exc), node)
        if name in reserved or name in declared_names: _fail('variable name is reserved or duplicate', node)
        declared_names.add(name)
        values = []
        for arg in node.value.args:
            sign = 1
            if isinstance(arg, ast.UnaryOp) and isinstance(arg.op, ast.USub): sign, arg = -1, arg.operand
            if not isinstance(arg, ast.Constant) or type(arg.value) not in (int, float): _fail('var needs number literals', node)
            values.append(sign * fp._number(arg.value, 'var'))
        default, low, high = values
        if not -fp.VARIABLE_LIMIT <= low < high <= fp.VARIABLE_LIMIT or not low <= default <= high:
            _fail('var needs low < high and a default in range', node)
        declarations.append((name, default, low, high))
    if len(declarations) > fp.MAX_VARIABLES: _fail('more than 8 variables')
    variable_names = {v[0] for v in declarations}
    local_reserved = set(funcs) | set(_ARITY) | set(fp.CONSTANTS) | variable_names | {'var', 'range'}
    for axis in ('x', 'y', 'z'):
        if axis not in funcs:
            if axis != 'z': _fail(f'{axis}(s, t, p) is required')
        elif [a.arg for a in funcs[axis].args.args] != ['s', 't', 'p']:
            _fail(f'{axis} needs exactly (s, t, p); state between frames comes later', funcs[axis])
    graph = {name: set() for name in funcs}
    callable_names = set(funcs) | set(_ARITY) | {'range', 'var'}
    for name, fn in funcs.items():
        args = fn.args
        for refused, message in (
                (args.posonlyargs, 'positional-only parameters are not allowed'),
                (args.vararg, '*args are not allowed'), (args.kwarg, '**kwargs are not allowed'),
                (args.kwonlyargs or args.kw_defaults, 'keyword-only parameters are not allowed'),
                (args.defaults, 'default arguments are not allowed'),
                (fn.decorator_list, 'decorators are not allowed'),
                (fn.returns, 'return annotations are not allowed'),
                (any(a.annotation for a in args.args), 'argument annotations are not allowed'),
                (getattr(fn, 'type_params', ()), 'type parameters are not allowed')):
            if refused: _fail(message, fn)
        if len(args.args) > MAX_PARAMETERS: _fail('more than 8 parameters', fn)
        locals_ = {a.arg for a in args.args}
        descendants = list(ast.walk(fn))
        call_targets = {id(node.func) for node in descendants if isinstance(node, ast.Call)}
        range_iters = {id(node.iter) for node in descendants if isinstance(node, ast.For)}
        for node in descendants:
            if isinstance(node, ast.FunctionDef) and node is not fn: _fail('nested FunctionDef is not allowed', node)
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.For)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if len(targets) != 1 or not isinstance(targets[0], ast.Name): _fail('assignment needs one Name target', node)
                locals_.add(targets[0].id)
        for local in locals_:
            if local in local_reserved: _fail(f'{local} cannot shadow a reserved name', fn)
        readable_names = locals_ | variable_names | set(fp.CONSTANTS)
        for node in descendants:
            if isinstance(node, ast.For):
                it = node.iter
                if (node.orelse or not isinstance(it, ast.Call) or not isinstance(it.func, ast.Name)
                        or it.func.id != 'range' or not 1 <= len(it.args) <= 3):
                    _fail('For needs range with 1 to 3 arguments and no else', node)
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name): _fail('call target must be a bare Name', node)
                called = node.func.id
                if node.keywords: _fail('keyword arguments are not allowed', node)
                if called in funcs:
                    graph[name].add(called)
                    arity = len(funcs[called].args.args)
                elif called in _ARITY: arity = _ARITY[called]
                elif called == 'range' and id(node) in range_iters: continue
                else: _fail(f'unknown function {called}', node)
                if len(node.args) != arity: _fail(f'{called} needs {arity} arguments', node)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id in callable_names:
                    if id(node) not in call_targets: _fail(f'{node.id} is a function; call it', node)
                elif node.id not in readable_names: _fail(f'unknown name {node.id}', node)
    for node, parent in nodes:
        if isinstance(node, (ast.List, ast.Tuple, ast.Dict)):
            if len(node.keys if isinstance(node, ast.Dict) else node.elts) > MAX_ITEMS:
                _fail(f'a {type(node).__name__.lower()} literal has at most 256 items', node)
            ancestor = parent
            while ancestor is not None:
                if isinstance(ancestor, (ast.List, ast.Tuple, ast.Dict)): _fail('nested containers are not allowed', node)
                ancestor = parents[id(ancestor)]
            if isinstance(node, ast.Dict) and any(not isinstance(k, ast.Constant) or type(k.value) is not str for k in node.keys):
                _fail('Dict keys must be strings; ** is not allowed', node)
        if isinstance(node, ast.Constant):
            value = node.value
            if type(value) is int:
                if abs(value) >= 2**63: _fail('integer literal exceeds int64', node)
            elif type(value) is float:
                if not math.isfinite(value): _fail('float literal must be finite', node)
            elif type(value) is str:
                if not (id(node) in string_keys or
                        (isinstance(parent, ast.Subscript) and parent.slice is node)):
                    _fail('strings are only dict keys', node)
            elif value is not None and type(value) is not bool: _fail('Constant type is not allowed', node)
    # Each function and call edge is visited once, without Python recursion.
    done = set()
    for start in graph:
        if start in done: continue
        path = [start]
        active = {start}
        todo = [iter(graph[start])]
        while todo:
            child = next(todo[-1], None)
            if child is None:
                todo.pop()
                done.add(path[-1])
                active.remove(path.pop())
            elif child in active:
                _fail('recursive functions: ' + ' -> '.join(path + [child]), funcs[child])
            elif child not in done:
                path.append(child)
                active.add(child)
                todo.append(iter(graph[child]))
    transform = _Transform()
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    tree = ast.fix_missing_locations(transform.visit(tree))
    return CheckedScript(compile(tree, '<script>', 'exec'), tuple(declarations), tuple(funcs), 'z' in funcs, tuple(transform.constants))


def _statement_count(body):
    """Count statements in this scope, including If branches but not loop bodies."""
    pending, count = list(body), 0
    while pending:
        node = pending.pop()
        count += 1
        if isinstance(node, ast.If): pending.extend(node.body + node.orelse)
    return count


class _Transform(ast.NodeTransformer):
    def __init__(self):
        self.constants = []
        self.axis = None

    def call(self, node, name, args):
        return ast.copy_location(ast.Call(ast.Name(name, ast.Load()), args, []), node)

    def constant(self, value, node):
        key = f'_k{len(self.constants)}'
        value = {int: np.int64, float: np.float64, bool: np.bool_}.get(type(value), lambda v: v)(value)
        self.constants.append((key, value))
        return ast.copy_location(ast.Name(key, ast.Load()), node)

    def visit_Constant(self, node): return self.constant(node.value, node)

    def visit_FunctionDef(self, node):
        cost = 1 + _statement_count(node.body)
        self.axis = node.name if node.name in 'xyz' and len(node.name) == 1 else None
        self.generic_visit(node)
        if self.axis:
            # Implicit returns must have the same output checks as explicit returns.
            node.body.append(ast.copy_location(ast.Return(self.call(node, '_output',
                [self.constant(self.axis, node), self.constant(None, node)])), node))
        node.body.insert(0, ast.copy_location(ast.Expr(self.call(node, '_tick', [self.constant(cost, node)])), node))
        self.axis = None
        return node

    def visit_For(self, node):
        cost = 1 + _statement_count(node.body)
        self.generic_visit(node)
        node.iter.args.insert(0, self.constant(cost, node.iter))
        return node

    def visit_Return(self, node):
        value = self.visit(node.value) if node.value else self.constant(None, node)
        if self.axis: value = self.call(node, '_output', [self.constant(self.axis, node), value])
        return ast.copy_location(ast.Return(value), node)

    def visit_BinOp(self, node):
        return self.call(node, '_bin', [self.constant(type(node.op).__name__, node), self.visit(node.left), self.visit(node.right)])

    def visit_AugAssign(self, node):
        value = self.call(node, '_bin', [self.constant(type(node.op).__name__, node), ast.copy_location(ast.Name(node.target.id, ast.Load()), node), self.visit(node.value)])
        return ast.copy_location(ast.Assign([node.target], value), node)

    def visit_UnaryOp(self, node):
        return self.call(node, {ast.USub: '_neg', ast.UAdd: '_pos', ast.Not: '_not'}[type(node.op)], [self.visit(node.operand)])

    def visit_BoolOp(self, node):
        values = [self.visit(v) for v in node.values]
        name = '_and' if isinstance(node.op, ast.And) else '_or'
        # Pair adjacent values on each level, retaining their evaluation order.
        while len(values) > 1:
            values = [self.call(node, name, values[i:i+2]) if i+1 < len(values) else values[i]
                      for i in range(0, len(values), 2)]
        return values[0]

    def visit_Compare(self, node):
        # Evaluate each operand once: duplicating middle ASTs can expand exponentially.
        return self.call(node, '_chain', [self.constant(tuple(type(op).__name__ for op in node.ops), node),
                                         self.visit(node.left)] + [self.visit(n) for n in node.comparators])

    def visit_IfExp(self, node): return self.call(node, '_where', [self.visit(node.test), self.visit(node.body), self.visit(node.orelse)])
    def visit_Subscript(self, node): return self.call(node, '_get', [self.visit(node.value), self.visit(node.slice)])
    def visit_Slice(self, node): return self.call(node, '_slice', [self.visit(n) if n else self.constant(None, node) for n in (node.lower, node.upper, node.step)])
    def visit_List(self, node): return self.call(node, '_list', [self.visit(n) for n in node.elts])
    def visit_Tuple(self, node): return self.call(node, '_tuple', [self.visit(n) for n in node.elts])
    def visit_Dict(self, node):
        keys = self.constant(tuple(k.value for k in node.keys), node)
        return self.call(node, '_dict', [keys] + [self.visit(n) for n in node.values])
    def visit_Call(self, node):
        name = node.func.id
        return self.call(node, '_w_' + name if name in _ARITY else '_range' if name == 'range' else name, [self.visit(a) for a in node.args])


@lru_cache(maxsize=256)
def _compiled(source): return check_script(source)


def compiled_script(source): return _compiled(source) if isinstance(source, str) else check_script(source)
def declared_variables(source): return compiled_script(source).declarations


def synced_variables(source, variables):
    old = {v.name: v for v in variables}
    return tuple(replace(old[name], value=min(max(old[name].value, low), high), low=low, high=high)
                 if name in old else fp.Variable(name, default, low, high)
                 for name, default, low, high in declared_variables(source))


@dataclass(frozen=True)
class ScriptCode:
    source: str = DEFAULT_SOURCE
    detail: int = DEFAULT_DETAIL
    variables: tuple = ()

    def document(self):
        return dict(source=self.source, detail=self.detail, variables=[v.document() for v in self.variables])

    @classmethod
    def read(cls, value):
        try:
            if not isinstance(value, dict) or set(value) != {'source', 'detail', 'variables'}: _fail('Script needs source, detail and variables only')
            variables = fp.FunctionPlot.read(dict(x='0', y='0', variables=value['variables'])).variables
            script = cls(value['source'], value['detail'], variables)
            validate_script(script)
            return script
        except ScriptError: raise
        except Exception as exc: raise ScriptError(str(exc)) from None

    def with_variable(self, name, value):
        result = replace(self, variables=tuple(replace(v, value=value) if v.name == name else v for v in self.variables))
        validate_script(result)
        return result


def validate_script(script):
    try:
        # These guards must precede lookup: True == 1 and 256. == 256.
        if not isinstance(script, ScriptCode): _fail('expected ScriptCode')
        if not isinstance(script.source, str): _fail('source must be text')
        if type(script.detail) is not int or not DETAIL_RANGE[0] <= script.detail <= DETAIL_RANGE[1]: _fail('Detail must be an integer in 2..4096')
        if not isinstance(script.variables, tuple): _fail('variables must match declarations')
        for v in script.variables:
            if not isinstance(v, fp.Variable): _fail('expected Variable')
            for key in ('value', 'low', 'high'): fp._number(getattr(v, key), f'Variable {v.name} {key}')
            validate_points(v.points, f'Variable {v.name}')
            if not isinstance(v.expression, str): _fail('variable expression must be text')
            # Constant-tempo baking produces two floats; changing tempo uses BeatClock.
            if type(v.clock) is BeatClock:
                if (not isinstance(v.clock.tempo_map, TempoMap) or
                        any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n)
                            for n in (v.clock.origin_beats, v.clock.beat_offset))):
                    _fail('variable clock has invalid tempo fields')
            else:
                if (type(v.clock) is not tuple or len(v.clock) not in (0, 2) or
                        any(not isinstance(n, float) or not math.isfinite(n) for n in v.clock)):
                    _fail('variable clock must be empty or a pair of finite floats')
        _validated(script)
    except ScriptError: raise
    except Exception as exc: raise ScriptError(str(exc)) from None


@lru_cache(maxsize=256)
def _validated(script):
    checked = compiled_script(script.source)
    if len(script.variables) != len(checked.declarations): _fail('variables must match declarations')
    for v, (name, default, low, high) in zip(script.variables, checked.declarations):
        if (v.name, v.low, v.high) != (name, low, high): _fail('variables must match declarations in order and range')
        fp.validate_variable(v)
        if v.expression: _variable_code(v.expression)


@lru_cache(maxsize=256)
def _variable_code(text):
    return compile(recurrence.parse_expression(text, label='Variable expression', variable=True), '<variable>', 'eval')


def variable_values(script, seconds, tempo):
    values = {}
    namespace = dict(recurrence.SCALARS, **fp.CONSTANTS, __builtins__={}, t=float(seconds),
                     p=float(tempo.beats(seconds) if hasattr(tempo, 'beats') else seconds*tempo/60.))
    for v in script.variables:
        try:
            value = v.value
            if v.expression:
                value = float(eval(_variable_code(v.expression), namespace))
            value *= float(gain_at(v.points, v.clock, seconds))
            if math.isnan(value): value = v.low
            values[v.name] = np.float64(min(max(value, v.low), v.high))
        except Exception: values[v.name] = np.float64(v.low)
    return values


def _numeric(value):
    return isinstance(value, (np.float64, np.int64, np.bool_)) or (isinstance(value, np.ndarray) and value.ndim == 1 and value.dtype.kind in 'fib')


def _scalar_result(value):
    # Some boolean arithmetic ufuncs produce int8; keep the script scalar set exact.
    if isinstance(value, np.ndarray):
        if value.ndim == 0: return _scalar_result(value[()])
        return value
    if isinstance(value, np.bool_): return value
    if isinstance(value, np.integer): return np.int64(value)
    return np.float64(value)


class _Runner:
    """Private per-evaluation namespace and allocation budget."""
    def __init__(self): self.ops, self.elements = 0, 0

    def tick(self, n=1):
        self.ops += n
        if self.ops > MAX_OPS: _fail(f'more than {MAX_OPS:,} operations in one frame')

    def count(self, size, weight=1):
        if size > MAX_ARRAY: _fail(f'array exceeds {MAX_ARRAY:,} elements')
        self.elements += size * weight
        if self.elements > MAX_ELEMENTS: _fail(f'more than {MAX_ELEMENTS:,} units of array work in one frame')

    def shape(self, args, label, weight=1):
        label = _OP_LABELS.get(label, label)
        if any(not _numeric(a) for a in args): _fail(f'{label} needs numbers or arrays')
        shape = np.broadcast_shapes(*(np.shape(a) for a in args))
        if len(shape) > 1: _fail('only 1-D arrays are allowed')
        if shape: self.count(shape[0], weight)

    def operation(self, function, args, label):
        self.tick()
        self.shape(args, label)
        return _scalar_result(function(*args))

    def chain(self, ops, *values):
        result = self.binary(ops[0], values[0], values[1])
        for i, op in enumerate(ops[1:], 1):
            result = self.operation(np.logical_and, (result, self.binary(op, values[i], values[i+1])), 'and')
        return result

    def binary(self, op, a, b):
        self.tick()
        if isinstance(a, np.float64) and isinstance(b, np.float64):
            return _OPS[op](a, b)
        self.shape((a, b), op, POWER_WEIGHT if op == 'Pow' else
                   HEAVY_WEIGHT if op in ('Mod', 'FloorDiv') else 1)
        if op == 'Pow':
            # Converting integer arrays creates array results too, before power runs.
            converted = []
            for value in (a, b):
                if isinstance(value, np.ndarray):
                    if value.dtype != np.float64: self.count(value.size)
                    converted.append(value.astype(np.float64, copy=False))
                else: converted.append(np.float64(value))
            return np.power(*converted)
        return _scalar_result(_OPS[op](a, b))

    def integer(self, value):
        if not isinstance(value, (np.int64, np.float64)) or not np.isfinite(value) or value != np.floor(value): _fail('index or count needs an integer-valued number')
        if value < -2**63 or value >= 2**63: _fail('integer index or count exceeds int64')
        return int(value)

    def range(self, cost, *args):
        self.tick()
        for value in range(*(self.integer(a) for a in args)):
            self.tick(cost)
            yield np.int64(value)

    def slice(self, *args):
        self.tick()
        return slice(*(None if a is None else self.integer(a) for a in args))

    def get(self, value, index):
        self.tick()
        if isinstance(value, dict):
            if not isinstance(index, str): _fail('dict index must be a string')
        elif isinstance(value, (np.ndarray, list, tuple)):
            if not isinstance(index, slice): index = self.integer(index)
            if isinstance(index, slice): self.count(len(range(*index.indices(len(value)))))
        else: _fail('index needs an array or container')
        result = value[index]
        return _scalar_result(result) if isinstance(result, np.generic) else result

    def container(self, kind, items, keys=None):
        self.tick(1 + len(items) // 8)
        if any(not _numeric(v) for v in items): _fail('containers cannot nest; items need numbers or arrays')
        self.count(len(items))
        return dict(zip(keys, items)) if keys is not None else kind(items)

    def wrapper(self, name, *args):
        items = args[0] if name == 'array' and isinstance(args[0], (list, tuple)) else ()
        self.tick(1 + len(items) // 8)
        if name == 'len':
            if not isinstance(args[0], (np.ndarray, list, tuple, dict)): _fail('len needs an array or container')
            return np.int64(len(args[0]))
        if name == 'array':
            seq = args[0]
            if not isinstance(seq, (list, tuple)) or any(not isinstance(v, (np.float64, np.int64, np.bool_)) for v in seq): _fail('array needs a list or tuple of numbers')
            self.count(len(seq))
            return np.array(seq, dtype=np.float64)
        if name in ('zeros', 'linspace'):
            n = self.integer(args[-1])
            if n < 1: _fail('array count must be in 1..65,536')
            self.count(n)
            if name == 'zeros': return np.zeros(n, dtype=np.float64)
            if any(not isinstance(a, (np.float64, np.int64, np.bool_)) for a in args[:2]): _fail('linspace needs numbers')
            return np.linspace(float(args[0]), float(args[1]), n)
        if any(not _numeric(a) for a in args): _fail(f'{name} needs numbers or arrays')
        if name in ('sum', 'mean'):
            self.count(np.size(args[0]))
            return np.float64(0 if np.size(args[0]) == 0 else getattr(np, name)(args[0]))
        if name in ('cumsum', 'diff'):
            if not isinstance(args[0], np.ndarray): _fail(f'{name} needs an array')
            self.count(max(0, args[0].size - (name == 'diff')))
            return getattr(np, name)(args[0]).astype(np.float64)
        if name == 'interp':
            x, xp, fp_ = args
            if not isinstance(xp, np.ndarray) or not isinstance(fp_, np.ndarray) or len(xp) != len(fp_) or len(xp) < 1: _fail('interp needs equal nonempty xp and fp arrays')
            if xp.dtype != np.float64 or fp_.dtype != np.float64:
                _fail('interp needs float arrays; use array(...) or arithmetic')
            self.shape((x,), name, HEAVY_WEIGHT)
            if not isinstance(x, np.ndarray): self.count(1, HEAVY_WEIGHT)
            self.count(len(xp))
            return np.interp(x, xp, fp_)
        self.shape(args, name, HEAVY_WEIGHT if name in HEAVY else 1)
        return np.asarray((np.where if name == 'where' else fp.FUNCTIONS[name])(*args), dtype=np.float64)[()]

    def run(self, checked, s, t, p, variables):
        namespace = dict(__builtins__={}, **dict(checked.constants), **variables,
                         **{k: np.float64(v) for k, v in fp.CONSTANTS.items()})
        namespace.update(_tick=self.tick, _bin=self.binary, _cmp=self.binary, _chain=self.chain,
                         _range=self.range, _slice=self.slice, _get=self.get,
                         _list=lambda *a: self.container(list, a), _tuple=lambda *a: self.container(tuple, a),
                         _dict=lambda keys, *a: self.container(dict, a, keys))
        def output(axis, value):
            self.tick()
            if not _numeric(value) or (isinstance(value, np.ndarray) and value.shape != s.shape):
                _fail(f'{axis} must return one value per point or one number')
            return value
        namespace['_output'] = output
        for name, fn in dict(_neg=np.negative, _pos=np.positive, _not=np.logical_not,
                             _and=np.logical_and, _or=np.logical_or, _where=np.where).items():
            namespace[name] = lambda *a, fn=fn, name=name: self.operation(fn, a, name)
        for name in _ARITY: namespace['_w_'+name] = lambda *a, name=name: self.wrapper(name, *a)
        exec(checked.code, namespace)
        # Decided by the checked functions, not the namespace: a variable may be named z in a flat script.
        return [namespace[axis](s, t, p) if axis in checked.functions else np.float64(0) for axis in 'xyz']


@dataclass(frozen=True)
class Report:
    error: str | None
    line: int | None
    average_ms: float
    nonfinite: bool
    runs: int


_reports = OrderedDict()
_report_lock = threading.Lock()


def report(script):
    if not _reportable(script): return None
    with _report_lock: return _reports.get((script.source, script.detail))


def _reportable(script):
    return isinstance(script, ScriptCode) and isinstance(script.source, str) and type(script.detail) is int


def _record(script, error, nonfinite, elapsed):
    if not _reportable(script): return
    key = (script.source, script.detail)
    with _report_lock:
        old = _reports.pop(key, None)
        runs = old.runs + 1 if old else 1
        average = old.average_ms + .2 * (elapsed - old.average_ms) if old else elapsed
        _reports[key] = Report(str(error) if error else None, error.line if error else None,
                               average, nonfinite or bool(old and old.nonfinite), runs)
        while len(_reports) > 128: _reports.popitem(last=False)


def evaluate(script, positions, seconds, tempo, frame=0, rate=60.):
    start, nonfinite, error = time.perf_counter(), False, None
    try:
        validate_script(script)
        checked = compiled_script(script.source)
        s = np.asarray(positions, dtype=np.float64)
        if s.ndim != 1 or s.size > MAX_ARRAY: _fail('positions need a 1-D array of at most 65,536 elements')
        s = s.copy()
        s.flags.writeable = False
        t = np.float64(seconds)
        p = np.float64(tempo.beats(seconds) if hasattr(tempo, 'beats') else seconds*tempo/60.)
        with np.errstate(all='ignore'):
            values = _Runner().run(checked, s, t, p, variable_values(script, seconds, tempo))
            result = np.empty((len(s), 3), dtype=np.float64)
            for i, value in enumerate(values):
                if not _numeric(value) or (isinstance(value, np.ndarray) and value.shape != s.shape):
                    _fail(f'{"xyz"[i]} must return one value per point or one number')
                finite = np.isfinite(value)
                nonfinite |= not bool(np.all(finite))
                result[:, i] = np.clip(np.where(finite, value, 0), -10, 10)
        result.flags.writeable = False
        return result
    except Exception as exc:
        line = getattr(exc, 'line', None)
        tb = exc.__traceback__
        while tb:
            if tb.tb_frame.f_code.co_filename == '<script>': line = tb.tb_lineno
            tb = tb.tb_next
        message = str(exc) if str(exc) else type(exc).__name__
        if line is not None and not message.startswith(f'line {line}:'):
            message = f'line {line}: {message}'
        error = ScriptError(message, line)
        raise error from None
    finally:
        _record(script, error, nonfinite, (time.perf_counter()-start)*1000)


def script_points(script, seconds, tempo, frame=0, rate=60.):
    try:
        validate_script(script)
        return _script_points(script, seconds, tempo, frame, rate)
    except ScriptError: raise
    except Exception as exc: raise ScriptError(str(exc)) from None


@lru_cache(maxsize=256)
def _script_points(script, seconds, tempo, frame=0, rate=60.):
    # The plan's own positions (k/(n-1)), so a full path and a window of it see the same s.
    return evaluate(script, np.arange(script.detail)/(script.detail-1), seconds, tempo, frame, rate)
