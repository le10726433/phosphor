"""Script security boundary, bounded execution and deterministic poses (no Qt)."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import unittest
from unittest.mock import patch

import numpy as np
from phosphor.engine import script_object as so
from phosphor.engine.function_plot import Variable
from phosphor.engine.script_object import (ScriptCode, ScriptError, check_script,
    evaluate, validate_script, variable_values, synced_variables, report, script_points)


def source(body, extra='', y='return s'):
    return extra + 'def x(s, t, p):\n' + ''.join('    '+line+'\n' for line in body.splitlines()) + 'def y(s, t, p):\n    '+y+'\n'


def run(body, positions=None, extra=''):
    return evaluate(ScriptCode(source(body, extra)), np.linspace(0, 1, 8) if positions is None else positions, 0., 120.)


class ScriptTests(unittest.TestCase):
    def test_variable_named_z_in_a_flat_script(self):
        # Without a z function, a variable named z is a value, never called as the z axis (overseer's grill).
        text = 'z = var(0.5, 0, 1)\ndef x(s, t, p):\n    return s * z\ndef y(s, t, p):\n    return s\n'
        positions = np.linspace(0, 1, 256)
        result = evaluate(ScriptCode(text, 256, synced_variables(text, ())), positions, 1.25, 120.)
        np.testing.assert_array_equal(result[:, 2], 0)
        np.testing.assert_array_equal(result[:, 0], positions * 0.5)

    def test_templates(self):
        # Other suites can retain geometry after the bounded reports have been evicted.
        so._script_points.cache_clear()
        for name, source_text, detail in so.TEMPLATES:
            with self.subTest(name=name):
                script = so.template_script(name)
                self.assertEqual((script.source, script.detail), (source_text, detail))
                validate_script(script)
                for seconds in (0., 1.25):
                    points = script_points(script, seconds, 120.)
                    self.assertEqual(points.shape, (detail, 3))
                    self.assertTrue(np.isfinite(points).all())
                    self.assertFalse(report(script).nonfinite)

    def test_weighted_array_work(self):
        a = np.linspace(0., 1., 100)
        runner = so._Runner(); runner.binary('Add', a, a); self.assertEqual(runner.elements, 100)
        runner = so._Runner(); runner.binary('Pow', a, a); self.assertEqual(runner.elements, 100*so.POWER_WEIGHT)
        runner = so._Runner(); runner.wrapper('sin', a); self.assertEqual(runner.elements, 100*so.HEAVY_WEIGHT)
        runner = so._Runner(); runner.wrapper('sqrt', a); self.assertEqual(runner.elements, 100)
        for op in ('Mod', 'FloorDiv'):
            runner = so._Runner(); runner.binary(op, a, a + 1)
            self.assertEqual(runner.elements, 100*so.HEAVY_WEIGHT)
        for name in ('square', 'saw', 'tri'):
            runner = so._Runner(); runner.wrapper(name, a)
            self.assertEqual(runner.elements, 100*so.HEAVY_WEIGHT)

    def test_points_validate_before_cache(self):
        script_points(ScriptCode(detail=256), 0., 120.)
        for invalid in (ScriptCode(detail=256.), ScriptCode(source=[]), None,
                        ScriptCode(detail=10**12), ScriptCode(detail=1)):
            with self.subTest(invalid=invalid), np.errstate(all='raise'):
                with self.assertRaises(ScriptError): script_points(invalid, 0., 120.)
        with patch.object(so, 'validate_script', side_effect=TypeError('bad')):
            with self.assertRaises(ScriptError): script_points(ScriptCode(), 0., 120.)

    def test_variable_guards_before_cache(self):
        text = source('return a', 'a = var(1, 0, 2)\n')
        variable = Variable('a', 1., 0., 2., points=((0., 1., 'linear'),), clock=(1., 0.))
        script = ScriptCode(text, variables=(variable,))
        validate_script(script)
        for fields in (dict(points=((0., True, 'linear'),)), dict(points=((False, 1., 'linear'),)),
                       dict(points=((0., float('nan'), 'linear'),)), dict(expression=False),
                       dict(clock=(True, 0.)), dict(clock=(1., False)), dict(clock=[1., 0.]),
                       dict(clock=(1.,)), dict(clock=(float('inf'), 0.))):
            with self.subTest(fields=fields), self.assertRaises(ScriptError):
                validate_script(replace(script, variables=(replace(variable, **fields),)))

    def test_beat_clock_fields(self):
        from phosphor.engine.tempo_map import BeatClock, TempoMap
        text = source('return a', 'a = var(1, 0, 2)\n')
        variable = Variable('a', 1., 0., 2., points=((0., 1., 'linear'),))
        good = BeatClock(TempoMap(120., ()), 0., 2.)
        validate_script(ScriptCode(text, variables=(replace(variable, clock=good),)))
        for clock in (replace(good, origin_beats=float('nan')), replace(good, beat_offset=True),
                      replace(good, origin_beats='0'), replace(good, tempo_map=None)):
            with self.subTest(clock=clock), self.assertRaises(ScriptError):
                validate_script(ScriptCode(text, variables=(replace(variable, clock=clock),)))

    def test_renamed_source_hostile(self):
        for text in (None, [], 'def x(:', 'def x(s,t,p):\n    return (',
                     'def x(s,t,p):\n    a = 1\n  return a'):
            with self.subTest(text=text), self.assertRaises(ScriptError): so.renamed_source(text, 'a', 'b')
        with patch.object(so.tokenize, 'generate_tokens', side_effect=AssertionError('tokenized')):
            with self.assertRaisesRegex(ScriptError, '16,000'): so.renamed_source(' '*100_000_000, 'a', 'b')
        with patch.object(so.tokenize, 'generate_tokens', side_effect=IndentationError('bad')):
            with self.assertRaises(ScriptError): so.renamed_source(so.DEFAULT_SOURCE, 'a', 'b')

    def test_renamed_source_unicode_lines(self):
        text = source('return a*s', '# a\u2028 comment\na = var(1,0,2)\n')
        expected = text.replace('a = var', 'b = var').replace('return a*s', 'return b*s')
        self.assertEqual(so.renamed_source(text, 'a', 'b'), expected)

    def test_interp_input_work(self):
        x = np.array([0., .5, 1.])
        xp = np.array([0., 1.])
        runner = so._Runner()
        np.testing.assert_array_equal(runner.wrapper('interp', x, xp, xp), x)
        self.assertEqual(runner.elements, len(x)*so.HEAVY_WEIGHT+len(xp))
        runner = so._Runner()
        self.assertEqual(runner.wrapper('interp', np.float64(.5), xp, xp), .5)
        self.assertEqual(runner.elements, so.HEAVY_WEIGHT+len(xp))
        original = so.np.interp
        with patch.object(so.np, 'interp', wraps=original) as interp:
            with self.assertRaisesRegex(ScriptError, f'{so.MAX_ELEMENTS:,} units of array work'):
                run('b = linspace(0,1,65536)\nfor i in range(100):\n    a = interp(0.5,b,b)\nreturn a')
            self.assertGreater(interp.call_count, 0)
            self.assertLessEqual(interp.call_count, 5)

    def test_interp_requires_float_arrays(self):
        for dtype in (np.bool_, np.int64):
            for index in (1, 2):
                args = [np.float64(.5), np.array([0., 1.]), np.array([0., 1.])]
                args[index] = args[index].astype(dtype)
                with self.subTest(dtype=dtype, index=index), patch.object(so.np, 'interp') as interp:
                    with self.assertRaisesRegex(ScriptError, 'interp needs float arrays; use array'):
                        so._Runner().wrapper('interp', *args)
                    interp.assert_not_called()
        with self.assertRaisesRegex(ScriptError, 'interp needs float arrays'):
            run('b = s < 0.5\nreturn interp(0.5,b,b)')

    def test_reduction_input_work(self):
        for name in ('sum', 'mean'):
            with self.subTest(name=name):
                runner = so._Runner()
                runner.wrapper(name, np.ones(8))
                self.assertEqual(runner.elements, 8)
                original = getattr(so.np, name)
                with patch.object(so.np, name, wraps=original) as reduction:
                    with self.assertRaisesRegex(ScriptError, f'{so.MAX_ELEMENTS:,} units of array work'):
                        run(f'b = zeros(65536)\nfor i in range(100):\n    a = {name}(b)\nreturn a')
                    self.assertGreater(reduction.call_count, 0)
                    self.assertLessEqual(reduction.call_count, 5)
                self.assertEqual(so._Runner().wrapper(name, np.float64(2)), 2)
                self.assertEqual(so._Runner().wrapper(name, np.array([])), 0)

    def test_list_item_limit(self):
        with self.assertRaisesRegex(ScriptError, 'a list literal has at most 256 items'):
            check_script(source('return ['+','.join(['1']*257)+']'))

    def test_tuple_item_limit(self):
        with self.assertRaisesRegex(ScriptError, 'a tuple literal has at most 256 items'):
            check_script(source('return ('+','.join(['1']*257)+')'))

    def test_dict_item_limit(self):
        with self.assertRaisesRegex(ScriptError, 'a dict literal has at most 256 items'):
            check_script(source('return {'+','.join(f"'k{i}':1" for i in range(257))+'}'))

    def test_item_check_operation_cost(self):
        items = tuple(np.float64(i) for i in range(256))
        for kind in (list, tuple, dict):
            runner = so._Runner()
            keys = tuple(str(i) for i in range(256)) if kind is dict else None
            value = runner.container(kind, items, keys)
            self.assertEqual(runner.ops, 33)
            self.assertEqual(len(value), so.MAX_ITEMS)
        runner = so._Runner()
        runner.wrapper('array', items)
        self.assertEqual(runner.ops, 33)
        for expression in ('['+','.join(['1']*256)+']', '('+','.join(['1']*256)+')'):
            with self.subTest(expression=expression[:20]), self.assertRaisesRegex(ScriptError, f'{so.MAX_OPS:,} operations'):
                run('for i in range(100):\n    a = array('+expression+')\nreturn s')

    def test_invalid_evaluation_and_reports(self):
        for script in (None, ScriptCode(source=[]), ScriptCode(detail=[])):
            with self.subTest(script=script):
                with self.assertRaises(ScriptError): evaluate(script, np.arange(8.), 0, 120)
                self.assertIsNone(report(script))
        self.assertIsNone(report(ScriptCode(detail=True)))
        self.assertIsNone(report(ScriptCode(detail=256.)))

    def test_boolean_chain_limit(self):
        for size in (17, 990):
            with self.subTest(size=size), self.assertRaisesRegex(ScriptError, 'BoolOp has at most 16 values') as caught:
                check_script(source('return '+' and '.join(['s']*size)))
            self.assertNotIn('could not be checked', str(caught.exception))

    def test_compare_chain_limit(self):
        with self.assertRaisesRegex(ScriptError, 'Compare has at most 16 comparators'):
            check_script(source('return '+' < '.join(['s']*18)))
        check_script(source('return '+' < '.join(['s']*17)))

    def test_balanced_boolean_tree(self):
        import ast
        for operator, helper in (('and', '_and'), ('or', '_or')):
            tree = ast.parse((' '+operator+' ').join(['s']*16), mode='eval')
            tree = so._Transform().visit(tree)
            stack, deepest = [(tree, 0)], 0
            while stack:
                node, depth = stack.pop()
                if isinstance(node, ast.Call) and node.func.id == helper: depth += 1
                deepest = max(deepest, depth)
                stack.extend((child, depth) for child in ast.iter_child_nodes(node))
            self.assertEqual(deepest, 4)
            np.testing.assert_array_equal(run('return '+(' '+operator+' ').join(['s']*16))[:, 0], np.linspace(0,1,8) != 0)

    def test_operator_error_labels(self):
        for operator in ('<', '<=', '==', '!=', '>', '>=', '+', '-', '*', '/', '//', '%', '**', 'and', 'or'):
            with self.subTest(operator=operator), self.assertRaises(ScriptError) as caught:
                run('return [1] '+operator+' 1')
            self.assertIn(operator+' needs numbers or arrays', str(caught.exception))
        for expression, label in (('not [1]', 'not'), ('-[1]', '-'), ('+[1]', '+'), ('[1] if True else 1', 'if-else')):
            with self.subTest(expression=expression), self.assertRaises(ScriptError) as caught: run('return '+expression)
            self.assertIn(label+' needs numbers or arrays', str(caught.exception))

    def test_integer_squaring(self):
        result = run('a = 2\nfor i in range(100):\n    a = a*a\nreturn a')
        self.assertTrue(np.isfinite(result).all())
        checked = check_script(source('return 2'))
        self.assertIsInstance(dict(checked.constants)['_k0'], np.int64)

    def test_power_growth(self):
        self.assertTrue(np.isfinite(run('return 2 ** 2 ** 2 ** 2 ** 2 ** 2')).all())

    def test_large_source_before_parse(self):
        with patch.object(so.ast, 'parse', side_effect=AssertionError('parsed')):
            with self.assertRaisesRegex(ScriptError, '16,000'): check_script(' '*100_000_000)

    def test_lines_before_parse(self):
        with patch.object(so.ast, 'parse', side_effect=AssertionError('parsed')):
            with self.assertRaisesRegex(ScriptError, '400'): check_script('\n'.join(['#']*401))

    def test_carriage_return_lines_before_parse(self):
        for separator in ('\r', '\r\n'):
            with self.subTest(separator=separator), patch.object(so.ast, 'parse', side_effect=AssertionError('parsed')):
                with self.assertRaisesRegex(ScriptError, '400'): check_script(separator.join(['#']*401))

    def test_statement_loop_budget(self):
        body = 'b = 1\nfor i in range(5000):\n    ' + ';'.join(['a = b']*780) + '\nreturn a'
        original = so._Runner.tick
        iterations = []
        def tick(runner, n=1):
            if n == 781: iterations.append(n)
            return original(runner, n)
        with patch.object(so._Runner, 'tick', tick):
            with self.assertRaisesRegex(ScriptError, f'{so.MAX_OPS:,} operations'): run(body)
        self.assertGreater(len(iterations), 0)
        self.assertLess(len(iterations), 20)

    def test_statement_entry_and_nested_costs(self):
        text = source('a = 0\nif t:\n    a = 1\nelse:\n    a = 2\nfor i in range(2):\n    if t:\n        a = 3\n    else:\n        a = 4\n    for j in range(3):\n        a = 5\nreturn a')
        # Function: assignment, If + 2 branches, For, Return, plus entry.
        # Outer iteration: If + 2 branches, nested For, plus iteration.
        original = so._Runner.tick
        costs = []
        def tick(runner, n=1):
            costs.append(int(n))
            return original(runner, n)
        with patch.object(so._Runner, 'tick', tick):
            evaluate(ScriptCode(text), np.arange(8.), 0, 120)
        self.assertEqual(costs[0], 7)
        self.assertEqual(costs.count(5), 2)
        # Six inner iterations (cost 2), plus y's entry (cost 2).
        self.assertEqual(costs.count(2), 7)

    def test_checker_linear_work(self):
        import ast
        import builtins
        texts = [source('b = 1\nfor i in range(5000):\n    '+';'.join(['a = b']*780)+'\nreturn a'),
                 source('b = s\n'+ 'b = min(b, s)\n'*380+'return b'),
                 source("a = {"+','.join(f"'k{i}':1" for i in range(250))+"}\nreturn s")]
        for text in texts:
            nodes = len(list(ast.walk(ast.parse(text))))
            checks, visits = 0, 0
            original = ast.iter_child_nodes
            def instance(value, types):
                nonlocal checks
                checks += 1
                return builtins.isinstance(value, types)
            def children(node):
                nonlocal visits
                visits += 1
                return original(node)
            with self.subTest(length=len(text)), patch.object(so, 'isinstance', instance, create=True), patch.object(ast, 'iter_child_nodes', children):
                check_script(text)
                self.assertLess(checks, 40*nodes)
                self.assertLess(visits, 4*nodes)

    def test_validation_and_expression_caches(self):
        text = source('return a', 'a = var(1, -10, 10)\n')
        script = ScriptCode(text, variables=(Variable('a', 1, -10, 10, 't+p'),))
        so._validated.cache_clear()
        so._variable_code.cache_clear()
        with patch.object(so.recurrence, 'parse_expression', wraps=so.recurrence.parse_expression) as parse:
            first = evaluate(script, np.arange(8.), 1, 120)
            for _ in range(5):
                np.testing.assert_array_equal(evaluate(script, np.arange(8.), 1, 120), first)
                variable_values(script, 1, 120)
                validate_script(replace(script))
            self.assertEqual(parse.call_count, 1)
            changed = replace(script, variables=(replace(script.variables[0], expression='t-p'),))
            evaluate(changed, np.arange(8.), 1, 120)
            self.assertEqual(parse.call_count, 2)
        self.assertEqual(so._validated.cache_info().maxsize, 256)
        self.assertEqual(so._variable_code.cache_info().maxsize, 256)
        self.assertEqual(so._compiled.cache_info().maxsize, 256)

    def test_validation_type_guards_before_cache(self):
        script = ScriptCode(detail=256)
        validate_script(script)
        for invalid in (replace(script, detail=256.), replace(script, detail=True),
                        replace(script, source=[]), replace(script, variables=[])):
            with self.subTest(invalid=invalid), self.assertRaises(ScriptError): validate_script(invalid)
        text = source('return a', 'a = var(1, 0, 2)\n')
        script = ScriptCode(text, variables=(Variable('a', 1, 0, 2),))
        validate_script(script)
        with self.assertRaises(ScriptError): validate_script(replace(script, variables=(replace(script.variables[0], value=True),)))

    def test_variable_declaration_error_line(self):
        with self.assertRaises(ScriptError) as caught: check_script(source('return s', '\npi = var(1,0,2)\n'))
        self.assertEqual(caught.exception.line, 2)
        self.assertIn('line 2:', str(caught.exception))

    def test_report_exponential_average(self):
        script = ScriptCode(source('return 2 # average test'))
        with so._report_lock: so._reports.pop((script.source, script.detail), None)
        for elapsed, expected in ((10., 10.), (20., 12.), (2., 10.)):
            so._record(script, None, False, elapsed)
            self.assertAlmostEqual(report(script).average_ms, expected)
        self.assertEqual(report(script).runs, 3)

    def test_call_budget(self):
        helpers = ''.join(f'def h{i}(a):\n    return h{i+1}(a)+h{i+1}(a)\n' for i in range(29))
        helpers += 'def h29(a):\n    return a\n'
        with self.assertRaisesRegex(ScriptError, f'{so.MAX_OPS:,} operations'): run('return h0(s)', extra=helpers)

    def test_runtime_line(self):
        script = ScriptCode(source("d = {'a': 1}\nreturn d['missing']"))
        with self.assertRaises(ScriptError) as caught: evaluate(script, np.arange(8.), 0, 120)
        self.assertEqual(caught.exception.line, 3)
        self.assertEqual(report(script).line, 3)
        self.assertIsNotNone(report(script).error)

    def test_wrong_output_line(self):
        script = ScriptCode(source('a = zeros(3)\nreturn a'))
        with self.assertRaises(ScriptError) as caught: evaluate(script, np.arange(8.), 0, 120)
        self.assertEqual(caught.exception.line, 3)

    def test_checker_limits(self):
        for text, message in ((source('return '+'+'.join(['s']*50)), 'AST nesting exceeds 40'),
                     (source('return array(['+','.join(['1']*4100)+'])'), 'more than 4,000 AST nodes'),
                     (source('return s', ''.join(f'def h{i}():\n    return 1\n' for i in range(31))), 'more than 32 functions'),
                     (source('return s', 'def helper(a,b,c,d,e,f,g,h,i):\n    return a\n'), 'more than 8 parameters')):
            with self.subTest(text=text[:100]), self.assertRaises(ScriptError) as caught: check_script(text)
            self.assertIn(message, str(caught.exception))

    def test_cache_and_immutable_checked(self):
        a = so.compiled_script(so.DEFAULT_SOURCE)
        self.assertIs(a, so.compiled_script(so.DEFAULT_SOURCE))
        with self.assertRaises(AttributeError): a.has_z = True
        self.assertIs(script_points(ScriptCode(), 3, 120), script_points(ScriptCode(), 3, 120))
        with self.assertRaises(ScriptError): so.compiled_script([])

    def test_state_message(self):
        for text in (source('return frame'), source('return s', 'state = var(1,0,2)\n')):
            with self.assertRaisesRegex(ScriptError, 'frame and state are not available yet'): check_script(text)

    def test_boolean_scalar_types(self):
        for body in ('return True//True', 'return not False', 'return +1', 'return 1 < 2 and 3 > 2', 'return where(True, 1, 0)'):
            np.testing.assert_array_equal(run(body)[:, 0], 1)

    def test_variable_update(self):
        text = source('return a', 'a = var(1,0,2)\n')
        script = ScriptCode(text, variables=synced_variables(text, ()))
        self.assertEqual(script.with_variable('a', 2).variables[0].value, 2)
        with self.assertRaises(ScriptError): script.with_variable('a', 3)

    def test_accepted_paths(self):
        cases = [
            ('a = 0\nfor i in range(10):\n    a += 1\nreturn a', '', 10),
            ('a = array([2, 3])\nreturn a[0]', '', 2),
            ('a = linspace(0, 1, 64)\nreturn a[0:5]', '', None),
            ('return radius*cos(tau*s*3)*cos(tau*s)', 'radius = var(0.5, -10.0, 10.0)\n', None),
            ('return r*s', 'r = var(-1, -2, 2)\n', None),
            ('a = zeros(len(s))\nfor i in range(4):\n    a = a+s/4\nreturn a', '', None),
            ('return helper(s)', 'def helper(a):\n    return sin(a)\n', None),
            ('if t < 0:\n    return 1\nelif t == 0:\n    return 2\nelse:\n    return 3', '', 2),
            ('return s if s < 0.5 else -s', '', None),
            ('return sum(diff(cumsum(array([1, 2, 3]))))', '', 5),
            ('return interp(s, array([0, 1]), array([0, 1]))', '', None),
            ('return mean(array([]))', '', 0),
            ('return (1, 2)[0]', '', 1),
            ('return 1 if 0 < t+1 < 2 else 0', '', 1),
        ]
        for body, prefix, expected in cases:
            with self.subTest(body=body):
                text = source(body, prefix)
                script = ScriptCode(text, variables=synced_variables(text, ()))
                points = np.linspace(0, 1, 5 if 'a[0:5]' in body else 8)
                result = evaluate(script, points, 0, 120)
                self.assertEqual(result.shape, (len(points), 3))
                self.assertTrue(np.isfinite(result).all())
                self.assertFalse(result.flags.writeable)
                np.testing.assert_array_equal(result[:, 2], 0)
                if expected is not None: np.testing.assert_array_equal(result[:, 0], expected)

    def test_lissajous_and_z(self):
        self.assertEqual(script_points(ScriptCode(), 0, 120).shape, (256, 3))
        text = source('return s')+'def z(s, t, p):\n    return 3\n'
        np.testing.assert_array_equal(evaluate(ScriptCode(text), np.arange(4.), 0, 120)[:, 2], 3)

    def test_determinism_and_split(self):
        script = ScriptCode()
        positions = np.linspace(0, 1, 64)
        a = evaluate(script, positions, 1, 120)
        self.assertEqual(a.tobytes(), evaluate(script, positions, 1, 120).tobytes())
        b = np.concatenate([evaluate(script, part, 1, 120) for part in np.array_split(positions, 2)])
        self.assertEqual(a.tobytes(), b.tobytes())

    def test_readonly_positions(self):
        positions = np.arange(8.)
        saved = positions.copy()
        original = so._Runner.run
        def inspect(runner, checked, s, *args):
            self.assertFalse(s.flags.writeable)
            self.assertFalse(np.shares_memory(s, positions))
            return original(runner, checked, s, *args)
        with patch.object(so._Runner, 'run', inspect): run('return s', positions)
        np.testing.assert_array_equal(positions, saved)

    def test_nonfinite_and_clip(self):
        script = ScriptCode(source('return 1/s', y='return log(-1)'))
        result = evaluate(script, np.array([0., .001, -.001]), 0, 120)
        np.testing.assert_array_equal(result[:, 0], [0, 10, -10])
        np.testing.assert_array_equal(result[:, 1], 0)
        self.assertTrue(report(script).nonfinite)

    def test_negative_fractional_power(self):
        script = ScriptCode(source('return (-1.0)**0.5'))
        np.testing.assert_array_equal(evaluate(script, np.arange(4.), 0, 120)[:, 0], 0)
        self.assertTrue(report(script).nonfinite)

    def test_reports_recovery_and_bound(self):
        script = ScriptCode(source('return 1/t'))
        evaluate(script, np.arange(4.), 0, 120)
        evaluate(script, np.arange(4.), 1, 120)
        self.assertIsNone(report(script).error)
        self.assertTrue(report(script).nonfinite)
        self.assertGreaterEqual(report(script).runs, 2)
        error_script = ScriptCode(source('return array([1, 2])'))
        with self.assertRaises(ScriptError): evaluate(error_script, np.arange(4.), 0, 120)
        evaluate(error_script, np.arange(2.), 0, 120)
        self.assertIsNone(report(error_script).error)
        for i in range(130): evaluate(ScriptCode(source(f'return {i}')), np.arange(2.), 0, 120)
        self.assertLessEqual(len(so._reports), 128)

    def test_variable_values(self):
        text = source('return a', 'a = var(1, -10, 10)\n')
        script = ScriptCode(text, variables=(Variable('a', 2, -10, 10),))
        self.assertEqual(variable_values(script, 1, 120)['a'], 2)
        varying = replace(script, variables=(replace(script.variables[0], expression='t+p'),))
        validate_script(varying)
        self.assertEqual(variable_values(varying, 2, 120)['a'], 6)
        with patch.object(so, 'gain_at', return_value=.5):
            self.assertEqual(variable_values(varying, 2, 120)['a'], 3)
        with patch.object(so, 'gain_at', return_value=100):
            self.assertEqual(variable_values(varying, 2, 120)['a'], 10)
        invalid = replace(script, variables=(replace(script.variables[0], expression='s'),))
        with self.assertRaises(ScriptError): validate_script(invalid)
        self.assertEqual(variable_values(invalid, 1, 120)['a'], -10)
        nan = replace(script, variables=(replace(script.variables[0], expression='sqrt(-1)'),))
        self.assertEqual(variable_values(nan, 1, 120)['a'], -10)

    def test_sync(self):
        old = (Variable('a', 8, -10, 10, 't', ((0., .5),)), Variable('removed'))
        text = source('return a', 'a = var(1, -2, 2)\nb = var(-1, -2, 2)\n')
        synced = synced_variables(text, old)
        self.assertEqual(synced[0], replace(old[0], value=2, low=-2, high=2))
        self.assertEqual(synced[1], Variable('b', -1, -2, 2))

    def test_document(self):
        text = source('return a', 'a = var(1, -2, 2)\n')
        script = ScriptCode(text, variables=synced_variables(text, ()))
        self.assertEqual(ScriptCode.read(script.document()), script)

    def test_checking_never_runs(self):
        with patch.object(so, 'evaluate', side_effect=AssertionError), patch.object(so._Runner, 'run', side_effect=AssertionError):
            check_script(so.DEFAULT_SOURCE)
            validate_script(ScriptCode())

    def test_concurrency(self):
        scripts = [ScriptCode(source(f'return sin(s*{i+1}+t)')) for i in range(4)]
        s = np.linspace(0, 1, 64)
        expected = [evaluate(script, s, 1, 120).tobytes() for script in scripts]
        def worker(i):
            for _ in range(200): self.assertEqual(evaluate(scripts[i], s, 1, 120).tobytes(), expected[i])
        with ThreadPoolExecutor(max_workers=4) as pool: list(pool.map(worker, range(4)))


# Each hostile form gets a separate unittest method and failure identity.
_CHECK_BAD = {
    'large_integer': source('return '+'9'*5000),
    'nested_brackets': source('return '+'('*5000+'s'+')'*5000),
    'nested_unary': source('return '+'-'*5000+'s'),
    'nested_list': source('return [[1, 2]]'),
    'subscript_assignment': source('a = [1]\na[0] = a\nreturn s'),
    'self_recursion': source('return x(s,t,p)'),
    'mutual_recursion': source('return y(s,t,p)', y='return x(s,t,p)'),
    'nested_def': source('def helper(a):\n    return a\nreturn s'),
    'default': source('return s').replace('x(s, t, p)', 'x(s, t, p=1)'),
    'arg_annotation': source('return s').replace('x(s, t, p)', 'x(s: int, t, p)'),
    'return_annotation': source('return s').replace('x(s, t, p):', 'x(s, t, p) -> int:'),
    'decorator': '@sin\n'+source('return s'),
    'args': source('return s').replace('x(s, t, p)', 'x(s, t, p, *a)'),
    'kwargs': source('return s').replace('x(s, t, p)', 'x(s, t, p, **a)'),
    'kwonly': source('return s').replace('x(s, t, p)', 'x(s, t, p, *, a)'),
    'x_posonly_signature': source('return s').replace('x(s, t, p)', 'x(s, /, t, p)'),
    'posonly': source('return helper(s)', 'def helper(a, /):\n    return a\n'),
    'star_target': source('a, *b = s\nreturn s'),
    'star_call': source('return sin(*s)'),
    'kwargs_call': source("return sin(**{'a': 1})"),
    'dict_unpack': source("a = {'a': 1}\nreturn {**a}"),
    'sin_value': source('a = sin\nreturn s'),
    'helper_value': source('a = helper\nreturn s', 'def helper(a):\n    return a\n'),
    'x_value': source('return x'),
    'shadow_sin': source('sin = 1\nreturn s'),
    'parameter_sin': source('return helper(s)', 'def helper(sin):\n    return 1\n'),
    'shadow_function': source('y = 1\nreturn s'),
    'shadow_variable': source('a = 1\nreturn s', 'a = var(1, 0, 2)\n'),
    'missing_x': 'def y(s,t,p):\n    return s\n',
    'missing_y': 'def x(s,t,p):\n    return s\n',
    'x_two_args': source('return s').replace('x(s, t, p)', 'x(s, t)'),
    'x_four_args': source('return s').replace('x(s, t, p)', 'x(s, t, p, q)'),
    'x_wrong_order': source('return s').replace('x(s, t, p)', 'x(t, s, p)'),
    'duplicate_var': source('return a', 'a = var(1,0,2)\na = var(1,0,2)\n'),
    'ninth_var': source('return s', ''.join(f'a{i} = var(1,0,2)\n' for i in range(9))),
    'module_assignment': 'a = 1\n'+source('return s'),
    'module_docstring': '"doc"\n'+source('return s'),
    'frame_function': source('return s', 'def frame():\n    return 0\n'),
    'state_parameter': source('return s', 'def helper(state):\n    return 0\n'),
    'state_local': source('state = 1\nreturn s'),
    'state_var': source('return s', 'state = var(1,0,2)\n'),
    'nontext': None,
}
for _local in ('len', 'range', 'var', 'pi'):
    _CHECK_BAD['shadow_'+_local] = source(f'{_local} = 1\nreturn s')
for _label, _body in {
    'lambda': 'return lambda: 1', 'attribute': 'return s.__class__', 'np': 'return np.sin(s)',
    'bases': 'return ().__class__.__bases__', 'import': 'import os\nreturn s',
    'from_import': 'from os import path\nreturn s', 'while': 'while s:\n    return s',
    'try': 'try:\n    return s\nexcept:\n    return 0', 'with': 'with s:\n    return s',
    'class': 'class C:\n    pass\nreturn s', 'global': 'global a\nreturn s',
    'nonlocal': 'nonlocal a\nreturn s', 'delete': 'del s\nreturn s', 'assert': 'assert s\nreturn s',
    'raise': 'raise s', 'pass': 'pass\nreturn s', 'break': 'for i in range(2):\n    break\nreturn s',
    'continue': 'for i in range(2):\n    continue\nreturn s', 'yield': 'return (yield s)', 'await': 'return (await s)',
    'match': 'match s:\n    case 1:\n        return s', 'walrus': 'return (a := 1)',
    'fstring': 'return f"{s}"', 'set': 'return {1,2}', 'listcomp': 'return [i for i in s]',
    'setcomp': 'return {i for i in s}', 'dictcomp': 'return {i:i for i in s}', 'generator': 'return (i for i in s)',
    'aug_subscript': 's[0] += 1\nreturn s', 'expression_statement': 'sin(s)\nreturn s',
    'bytes': "return b'a'", 'complex': 'return 1j', 'ellipsis': 'return ...',
    'private': '_a = 1\nreturn s', 'dunder': 'return __builtins__',
    'var_inside': 'a = var(1,0,2)\nreturn s', 'var_expression': 'return 1+var(1,0,2)',
    'range_value': 'a = range\nreturn s', 'range_outside': 'a = range(3)\nreturn s',
}.items(): _CHECK_BAD[_label] = source(_body)
_CHECK_BAD['async'] = source('return s').replace('def x', 'async def x')
_CHECK_BAD['async_await'] = source('return (await s)').replace('def x', 'async def x')
for _call in ("__import__('os')", "eval('1')", 'exec(s)', 'open(s)', 'getattr(s,s)', 'globals()'):
    _CHECK_BAD['builtin_'+_call.split('(')[0]] = source('return '+_call)
for _i, _args in enumerate(("'a',0,2", '1,0,2,integer=True', 'True,0,2', 'sin(1),0,2', '1,2,2', '1,3,2', '3,0,2')):
    _CHECK_BAD['bad_var_'+str(_i)] = source('return s', f'a = var({_args})\n')

_RUN_BAD = {
    'list_doubling': 'a = [1,2]\nfor i in range(10):\n    a = a+a\nreturn s',
    'container_growth': 'a = [1,2]\nfor i in range(10):\n    a = [a,a]\nreturn s',
    'index_none': 'return s[None]', 'index_tuple': 'return s[0,1]', 'index_fraction': 'return s[1.5]',
    'list_augassign': 'a = [1,2]\na += [3]\nreturn s', 'list_sin': 'return sin([1,2])',
    'dict_linspace': "return linspace({'a':1},1,8)", 'range_huge': 'for i in range(1e9):\n    a = i\nreturn s',
    'range_fraction': 'for i in range(1.5):\n    a = i\nreturn s',
    'linspace_huge': 'return linspace(0,1,10**9)', 'zeros_huge': 'return zeros(70000)',
    'element_budget': 'for i in range(10):\n    a = zeros(65536)\nreturn s',
    'wrong_length': 'return zeros(3)', 'two_element_return': 'return [1,2]',
    'dimension_index': 'return s[:,None]', 'unbound': 'a = a+1\nreturn a',
}


_CHECK_MESSAGES = {
    'large_integer': 'integer string conversion', 'nested_brackets': 'too many nested parentheses',
    # 5,000 unary minuses overflow the parser's stack on Windows; macOS parses them and the depth check refuses.
    'nested_unary': ('recursion depth', 'AST nesting exceeds 40'), 'nested_list': 'nested containers are not allowed',
    'subscript_assignment': 'assignment needs one Name target',
    'self_recursion': 'recursive functions: x -> x', 'mutual_recursion': 'recursive functions:',
    'nested_def': 'nested FunctionDef is not allowed', 'default': 'default arguments are not allowed',
    'arg_annotation': 'argument annotations are not allowed', 'return_annotation': 'return annotations are not allowed',
    'decorator': 'decorators are not allowed', 'args': '*args are not allowed', 'kwargs': '**kwargs are not allowed',
    'kwonly': 'keyword-only parameters are not allowed', 'posonly': 'positional-only parameters are not allowed',
    'x_posonly_signature': 'x needs exactly (s, t, p)',
    'star_target': 'Starred is not allowed', 'star_call': 'Starred is not allowed',
    'kwargs_call': 'keyword is not allowed', 'dict_unpack': 'Dict keys must be strings; ** is not allowed',
    'sin_value': 'sin is a function; call it', 'helper_value': 'helper is a function; call it',
    'x_value': 'x is a function; call it', 'missing_x': 'x(s, t, p) is required',
    'missing_y': 'y(s, t, p) is required', 'duplicate_var': 'variable name is reserved or duplicate',
    'ninth_var': 'more than 8 variables', 'module_assignment': 'module assignments must declare var',
    'module_docstring': 'Expr is not allowed', 'nontext': 'source must be text',
    'aug_subscript': 'assignment needs one Name target', 'expression_statement': 'Expr is not allowed',
    'bytes': 'Constant type is not allowed', 'complex': 'Constant type is not allowed',
    'ellipsis': 'Constant type is not allowed', 'private': 'private names are not allowed',
    'dunder': 'private names are not allowed', 'var_inside': 'unknown function var',
    'var_expression': 'unknown function var', 'range_value': 'range is a function; call it',
    'range_outside': 'unknown function range', 'builtin___import__': 'private names are not allowed',
}
for _label in ('shadow_sin', 'parameter_sin', 'shadow_function', 'shadow_variable', 'shadow_len', 'shadow_range', 'shadow_var', 'shadow_pi'):
    _CHECK_MESSAGES[_label] = 'cannot shadow a reserved name'
for _label in ('frame_function', 'state_parameter', 'state_local', 'state_var'):
    _CHECK_MESSAGES[_label] = 'frame and state are not available yet'
for _label in ('x_two_args', 'x_four_args', 'x_wrong_order'):
    _CHECK_MESSAGES[_label] = 'x needs exactly (s, t, p)'
for _label, _construct in dict(lambda_='Lambda', attribute='Attribute', np='Attribute', bases='Attribute',
        import_='Import', from_import='ImportFrom', while_='While', try_='Try', with_='With', class_='ClassDef',
        global_='Global', nonlocal_='Nonlocal', delete='Delete', assert_='Assert', raise_='Raise', pass_='Pass',
        break_='Break', continue_='Continue', yield_='Yield', await_='Await', match='Match', walrus='NamedExpr',
        fstring='JoinedStr', set='Set', listcomp='ListComp', setcomp='SetComp', dictcomp='DictComp',
        generator='GeneratorExp', async_='AsyncFunctionDef', async_await='AsyncFunctionDef').items():
    _CHECK_MESSAGES[_label.rstrip('_')] = _construct+' is not allowed'
for _name in ('eval', 'exec', 'open', 'getattr', 'globals'):
    _CHECK_MESSAGES['builtin_'+_name] = 'unknown function '+_name
for _i in range(7):
    _CHECK_MESSAGES['bad_var_'+str(_i)] = ('keyword is not allowed' if _i == 1 else
        'var needs number literals' if _i in (0, 2, 3) else 'var needs low < high and a default in range')

_RUN_MESSAGES = {
    'list_doubling': '+ needs numbers or arrays', 'container_growth': 'containers cannot nest',
    'index_none': 'index or count needs an integer-valued number',
    'index_tuple': 'index or count needs an integer-valued number',
    'index_fraction': 'index or count needs an integer-valued number',
    'list_augassign': '+ needs numbers or arrays', 'list_sin': 'sin needs numbers or arrays',
    'dict_linspace': 'linspace needs numbers', 'range_huge': f'{so.MAX_OPS:,} operations',
    'range_fraction': 'index or count needs an integer-valued number',
    'linspace_huge': 'array exceeds 65,536 elements', 'zeros_huge': 'array exceeds 65,536 elements',
    'element_budget': f'{so.MAX_ELEMENTS:,} units of array work', 'wrong_length': 'x must return one value per point or one number',
    'two_element_return': 'x must return one value per point or one number',
    # The tuple contains a slice, so this form is stopped at the container guard.
    'dimension_index': 'containers cannot nest', 'unbound': "cannot access local variable 'a'",
}


def _checker_case(text, expected):
    def test(self):
        with self.assertRaises(ScriptError) as caught: check_script(text)
        accepted = (expected,) if isinstance(expected, str) else expected
        self.assertTrue(any(message in str(caught.exception) for message in accepted), str(caught.exception))
    return test


def _runner_case(body, expected):
    def test(self):
        check_script(source(body))
        with self.assertRaises(ScriptError) as caught: run(body)
        self.assertIn(expected, str(caught.exception))
    return test


for _label, _text in _CHECK_BAD.items(): setattr(ScriptTests, 'test_refuse_'+_label, _checker_case(_text, _CHECK_MESSAGES[_label]))
for _label, _body in _RUN_BAD.items(): setattr(ScriptTests, 'test_runtime_'+_label, _runner_case(_body, _RUN_MESSAGES[_label]))


def _document_case(change, expected):
    def test(self):
        document = ScriptCode().document()
        change(document)
        with self.assertRaises(ScriptError) as caught: ScriptCode.read(document)
        self.assertIn(expected, str(caught.exception))
    return test


for _label, _change in {
    'extra': lambda d: d.update(extra=1), 'missing': lambda d: d.pop('source'),
    'bool_detail': lambda d: d.update(detail=True), 'float_detail': lambda d: d.update(detail=256.),
    'low_detail': lambda d: d.update(detail=1), 'high_detail': lambda d: d.update(detail=4097),
    'variables_mismatch': lambda d: d.update(variables=[Variable('a').document()]),
    'source_refused': lambda d: d.update(source='import os'),
}.items():
    _message = ('source, detail and variables only' if _label in ('extra', 'missing') else
                'Detail must be an integer' if _label.endswith('detail') else
                'variables must match declarations' if _label == 'variables_mismatch' else 'Import is not allowed')
    setattr(ScriptTests, 'test_document_refuse_'+_label, _document_case(_change, _message))


if __name__ == '__main__': unittest.main()
