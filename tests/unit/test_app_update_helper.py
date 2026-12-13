"""Qt-free API checks and real Windows PowerShell update/rollback exercises."""

from contextlib import nullcontext
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from phosphor.storage import app_update_helper as helper


class HelperAPITests(unittest.TestCase):
    def make_env(self, **overrides):
        values = dict(pid=123, app_dir=Path('app'), new_dir=Path('app.new'),
                      old_dir=Path('app.old'), failed_dir=Path('app.failed'),
                      state_dir=Path('state'), token='token', version='1.2.3')
        values.update(overrides)
        return helper.environment(**values)

    def test_command_and_powershell_path(self):
        path = Path('state') / 'helper [test].ps1'
        self.assertEqual(helper.command(path), [
            helper.powershell_path(), '-NoProfile', '-ExecutionPolicy',
            'Bypass', '-WindowStyle', 'Hidden', '-File', str(path)])
        self.assertTrue(helper.powershell_path().replace('/', '\\').endswith(
            r'WindowsPowerShell\v1.0\powershell.exe'))
        with patch.dict(os.environ, {'SystemRoot': 'custom-windows'}):
            self.assertEqual(helper.powershell_path(), os.path.join(
                'custom-windows', 'System32', 'WindowsPowerShell', 'v1.0',
                'powershell.exe'))

    def test_environment(self):
        base = {'_PYI_APPLICATION_HOME_DIR': 'old', '_MEIPASS2': 'old',
                '_pyi_archive_file': 'old', '_meipass': 'old',
                'KEEP': 'yes', 'PYINSTALLER_RESET_ENVIRONMENT': '0'}
        original = base.copy()
        env = self.make_env(base=base, show='Hidden', exe_name='fake.cmd')
        self.assertEqual(base, original)
        self.assertFalse(any(key.upper().startswith(('_PYI_', '_MEIPASS'))
                             for key in env))
        self.assertEqual(env['KEEP'], 'yes')
        self.assertEqual(env['PYINSTALLER_RESET_ENVIRONMENT'], '1')
        expected = dict(PID='123', APP_DIR='app', NEW_DIR='app.new',
                        OLD_DIR='app.old', FAILED_DIR='app.failed',
                        STATE_DIR='state', TOKEN='token', VERSION='1.2.3',
                        EXE='fake.cmd', WAIT_EXIT='120', WAIT_START='180',
                        RETRIES='25', RETRY_MS='200', SHOW='Hidden')
        self.assertEqual({key: env[helper.ENV_PREFIX + key] for key in expected},
                         expected)
        self.assertTrue(all(isinstance(value, str) for value in env.values()))
        self.assertNotIn(helper.ENV_PREFIX + 'TEST_FAIL', env)
        with self.assertRaises(ValueError):
            self.make_env(show='Minimized')

    def test_environment_defaults_to_process_copy(self):
        with patch.dict(os.environ, {'KEEP': 'inherited'}, clear=True):
            env = self.make_env()
            self.assertEqual(env['KEEP'], 'inherited')
            self.assertNotIn('PYINSTALLER_RESET_ENVIRONMENT', os.environ)

    def test_environment_empty_base_does_not_inherit(self):
        with patch.dict(os.environ, {'KEEP': 'inherited'}):
            env = self.make_env(base={})
        self.assertNotIn('KEEP', env)
        self.assertTrue(all(key == 'PYINSTALLER_RESET_ENVIRONMENT' or
                            key.startswith(helper.ENV_PREFIX) for key in env))
        self.assertEqual(len(env), 15)

    def test_script_protocol_and_syntax(self):
        script = helper.script_text()
        script.encode('ascii')
        self.assertIn('Set-StrictMode -Version 2', script)
        self.assertIn("$ErrorActionPreference = 'Stop'", script)
        for suffix in ('APP_DIR', 'NEW_DIR', 'OLD_DIR', 'FAILED_DIR', 'STATE_DIR',
                       'TOKEN', 'VERSION', 'EXE', 'PID', 'WAIT_EXIT',
                       'WAIT_START', 'RETRIES', 'RETRY_MS', 'SHOW'):
            self.assertIn('$env:PHOSPHOR_UPDATE_' + suffix, script)
        self.assertNotIn('invoke-expression', script.lower())
        self.assertIsNone(re.search(r'\$(?:pid|host|args|input|error)\b',
                                    script, re.IGNORECASE))
        for line in script.splitlines():
            if re.search(r'\b(?:Test-Path|Remove-Item)\b', line):
                self.assertIn('-LiteralPath', line)

    def test_write_script(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / 'nested' / 'state'
            script = helper.write_script(state)
            self.assertEqual(script, state / helper.SCRIPT_NAME)
            self.assertTrue(script.read_bytes().startswith(b'\xef\xbb\xbf'))
            self.assertEqual(script.read_text(encoding='utf-8-sig'),
                             helper.script_text())

    def test_launch(self):
        calls = []
        result = object()

        def popen(*positional, **options):
            calls.append((positional, options))
            return result

        env = self.make_env(base={'KEEP': 'yes'})
        script = Path('state') / helper.SCRIPT_NAME
        self.assertIs(helper.launch(script, env, Path('state'), popen), result)
        positional, options = calls[0]
        self.assertEqual(positional, (helper.command(script),))
        self.assertIs(options['env'], env)
        self.assertEqual(options['cwd'], 'state')
        self.assertTrue(options['close_fds'])
        for stream in ('stdin', 'stdout', 'stderr'):
            self.assertEqual(options[stream], subprocess.DEVNULL)
        if sys.platform == 'win32':
            self.assertEqual(options['creationflags'],
                             subprocess.CREATE_NO_WINDOW
                             | subprocess.CREATE_NEW_PROCESS_GROUP
                             | subprocess.CREATE_BREAKAWAY_FROM_JOB)
        else:
            self.assertEqual(options['creationflags'], 0)

    def test_launch_breakaway_retry(self):
        calls = []
        result = object()

        def popen(*positional, **options):
            calls.append((positional, options))
            if len(calls) == 1:
                raise OSError('job does not allow breakaway')
            return result

        with patch.object(helper.sys, 'platform', 'win32'), \
                patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True), \
                patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200, create=True), \
                patch.object(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0x01000000, create=True):
            self.assertIs(helper.launch('helper.ps1', {}, 'state', popen), result)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1]['creationflags'], 0x09000200)
        self.assertEqual(calls[1][1]['creationflags'], 0x08000200)
        self.assertEqual(calls[0][0], calls[1][0])
        for key in ('env', 'cwd', 'close_fds', 'stdin', 'stdout', 'stderr'):
            self.assertEqual(calls[0][1][key], calls[1][1][key])

    def test_launch_second_error_propagates(self):
        calls = []

        def popen(*positional, **options):
            calls.append(options)
            raise OSError('cannot launch')

        with self.assertRaises(OSError):
            helper.launch('helper.ps1', {}, 'state', popen)
        self.assertEqual(len(calls), 2)


@unittest.skipUnless(sys.platform == 'win32' and
                     os.path.exists(helper.powershell_path()),
                     'requires Windows PowerShell 5.1')
class RealPowerShellTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.helper_processes = {}
        self.addCleanup(self.wait_processes)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        for name, args, result in (
                ('OpenProcess', [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD],
                 wintypes.HANDLE),
                ('GetProcessTimes', [wintypes.HANDLE] +
                 [ctypes.POINTER(wintypes.FILETIME)] * 4, wintypes.BOOL),
                ('CreateToolhelp32Snapshot', [wintypes.DWORD, wintypes.DWORD],
                 wintypes.HANDLE),
                ('Process32FirstW', [wintypes.HANDLE, ctypes.c_void_p], wintypes.BOOL),
                ('Process32NextW', [wintypes.HANDLE, ctypes.c_void_p], wintypes.BOOL),
                ('WaitForSingleObject', [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
                ('CloseHandle', [wintypes.HANDLE], wintypes.BOOL)):
            function = getattr(self.kernel, name)
            function.argtypes = args
            function.restype = result
        # Brackets, quotes, spaces and Unicode exercise literal paths/ShellExecute.
        self.root = Path(self.temp.name) / "update [literal] ' caf\u00e9"
        self.app = self.root / 'app'
        self.new = self.root / 'app.new'
        self.old = self.root / 'app.old'
        self.failed = self.root / 'app.failed'
        self.ready = self.root / 'app.new-ready'
        self.state = self.root / 'state'
        self.state.mkdir(parents=True)
        self.pending = self.state / 'pending.json'
        self.pending.write_text('{}', encoding='utf-8')
        self.token = 'test-token'
        self.marker = self.state / ('started-' + self.token)
        self.write_app(self.app, 'old')
        self.write_app(self.new, 'new', marker=True)
        self.script = helper.write_script(self.state)
        self.output = ''

    def write_app(self, folder, version, marker=False):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'version.txt').write_text(version, encoding='ascii')
        lines = ['@echo off',
                 'echo ' + version + '>>"%PHOSPHOR_UPDATE_STATE_DIR%\\launched.txt"']
        if marker:
            lines.append('echo started>"%PHOSPHOR_UPDATE_STATE_DIR%\\started-%PHOSPHOR_UPDATE_TOKEN%"')
        lines.append('exit /b ' + ('0' if marker or version == 'old' else '3'))
        (folder / 'fake.cmd').write_bytes(('\r\n'.join(lines) + '\r\n').encode('ascii'))

    def diagnostics(self):
        log = self.state / 'helper.log'
        return ('\nhelper.log:\n' + (log.read_text(encoding='utf-8-sig')
                                   if log.exists() else '(missing)')
                + '\nPowerShell output:\n' + self.output)

    def _formatMessage(self, msg, standardMsg):
        return super()._formatMessage(msg, standardMsg) + self.diagnostics()

    def process_created(self, handle):
        times = [wintypes.FILETIME() for _ in range(4)]
        if not self.kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def reused(self, pid, created):
        """True when pid is alive but was created at another time than the tree member it was."""
        handle = self.kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False  # Exited: Toolhelp keeps its children's parent PID, so walk them.
        try:
            return self.process_created(handle) != created
        finally:
            self.kernel.CloseHandle(handle)

    def process_snapshot(self):
        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                        ('th32ProcessID', wintypes.DWORD),
                        ('th32DefaultHeapID', ctypes.c_size_t),
                        ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                        ('th32ParentProcessID', wintypes.DWORD),
                        ('pcPriClassBase', wintypes.LONG), ('dwFlags', wintypes.DWORD),
                        ('szExeFile', wintypes.WCHAR * 260)]

        snapshot = self.kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if snapshot == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        children = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            found = self.kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while found:
                children.setdefault(entry.th32ParentProcessID, []).append(
                    (entry.th32ProcessID, entry.szExeFile))
                found = self.kernel.Process32NextW(snapshot, ctypes.byref(entry))
            if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self.kernel.CloseHandle(snapshot)
        return children

    def wait_processes(self):
        deadline = time.monotonic() + 15
        # Keep exited parents as walk roots: Toolhelp preserves orphan parent PIDs.
        known = dict(self.helper_processes)
        # An exited process can stay in the snapshot while another process holds a handle to it;
        # remember it so a later pass doesn't wait on it again (and loop forever).
        finished = set()
        while known:
            children = self.process_snapshot()
            pending = list(known.items())
            visited = set()
            handles = []
            alive = []
            try:
                while pending:
                    pid, (created, name) = pending.pop()
                    if pid in visited:
                        continue
                    visited.add(pid)
                    if self.reused(pid, created):
                        continue  # The member exited and its PID now names another process (HF5 review).
                    for child_pid, child_name in children.get(pid, []):
                        # Query creation time as well as waiting, to reject reused PIDs.
                        handle = self.kernel.OpenProcess(0x1000 | 0x100000, False,
                                                         child_pid)
                        if not handle:
                            error = ctypes.get_last_error()
                            if error in (5, 87):  # Exited since the snapshot, or not ours to wait on.
                                continue
                            raise ctypes.WinError(error)
                        try:
                            child_created = self.process_created(handle)
                            if child_created < created:
                                continue
                            identity = (child_created, child_name)
                            if child_pid in known and known[child_pid] != identity:
                                continue
                            if (child_pid, identity) in finished:
                                pending.append((child_pid, identity))
                                continue
                            known[child_pid] = identity
                            pending.append((child_pid, identity))
                            handles.append((child_pid, child_name, handle))
                            handle = None
                        finally:
                            if handle:
                                self.kernel.CloseHandle(handle)
                for pid, name, handle in handles:
                    remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                    result = self.kernel.WaitForSingleObject(handle, remaining_ms)
                    if result == 258:  # WAIT_TIMEOUT
                        alive.append((pid, name))
                    elif result == 0:
                        finished.add((pid, known[pid]))
                    elif result != 0:
                        raise ctypes.WinError(ctypes.get_last_error())
            finally:
                for _, _, handle in handles:
                    self.kernel.CloseHandle(handle)
            if alive and time.monotonic() >= deadline:
                self.fail('helper process tree did not exit within 15 seconds: ' +
                          ', '.join(f'{pid} ({name})' for pid, name in alive))
            # Resnapshot after waiting so late grandchildren are included.
            if not handles:
                return

    def run_helper(self, locked=None, test_failure=None, **overrides):
        child = subprocess.Popen([sys.executable, '-c',
                                  'import time; time.sleep(1)'])
        values = dict(pid=child.pid, app_dir=self.app, new_dir=self.new,
                      old_dir=self.old, failed_dir=self.failed,
                      state_dir=self.state, token=self.token, version='1.2.3',
                      exe_name='fake.cmd', show='Hidden', retries=5,
                      retry_ms=200, wait_exit=10, wait_start=20)
        values.update(overrides)
        env = helper.environment(**values)
        env.pop(helper.ENV_PREFIX + 'TEST_FAIL', None)
        if test_failure:
            env[helper.ENV_PREFIX + 'TEST_FAIL'] = test_failure
        try:
            with (open(locked, 'a') if locked else nullcontext()):
                completed = subprocess.Popen(
                    helper.command(self.script), env=env, cwd=self.state,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                handle = self.kernel.OpenProcess(0x1000 | 0x100000, False, completed.pid)
                if not handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    self.helper_processes[completed.pid] = (
                        self.process_created(handle), 'powershell.exe')
                finally:
                    self.kernel.CloseHandle(handle)
                try:
                    output, _ = completed.communicate(timeout=60)
                except subprocess.TimeoutExpired as exc:
                    completed.kill()
                    completed.communicate()
                    self.output = repr(exc.output)
                    self.fail('helper exceeded 60 seconds' + self.diagnostics())
                self.output = output.decode(errors='replace')
        finally:
            child.wait(timeout=12)
        self.assertFalse(self.pending.exists(), 'pending.json was not cleared')
        return completed.returncode

    def wait_launched(self, expected):
        launched = self.state / 'launched.txt'
        deadline = time.monotonic() + 10
        actual = []
        while time.monotonic() < deadline:
            if launched.exists():
                actual = launched.read_text(encoding='ascii').splitlines()
                if actual == expected:
                    return
            time.sleep(0.05)
        self.assertEqual(actual, expected)

    def error_text(self):
        path = self.state / 'error.txt'
        self.assertTrue(path.exists(), 'error.txt missing')
        message = path.read_text(encoding='utf-8-sig')
        self.assertIn('helper.log', message)
        return message

    def assert_old(self):
        self.assertTrue(self.app.is_dir(), 'original install path missing')
        self.assertEqual((self.app / 'version.txt').read_text(encoding='ascii'), 'old')
        self.assertFalse(self.old.exists())

    def assert_success(self):
        self.assertEqual(self.run_helper(), 0)
        self.assertEqual((self.app / 'version.txt').read_text(encoding='ascii'), 'new')
        for folder in (self.new, self.old, self.ready):
            self.assertFalse(folder.exists(), str(folder))
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.state / 'error.txt').exists())
        self.wait_launched(['new'])

    def test_success(self):
        self.assert_success()

    def test_success_clears_leftover_failed_and_ready(self):
        for folder in (self.failed, self.ready):
            folder.mkdir()
            (folder / 'arbitrary.txt').write_text('leftover', encoding='ascii')
        self.assert_success()
        self.assertFalse(self.failed.exists())

    def test_success_clears_recognized_old(self):
        self.write_app(self.old, 'older')
        self.assert_success()

    def test_success_clears_readme_only_old(self):
        self.old.mkdir()
        (self.old / 'readME.MD').write_text('leftover', encoding='ascii')
        self.assert_success()

    def test_success_clears_internal_only_old(self):
        (self.old / '_internal').mkdir(parents=True)
        self.assert_success()

    def test_success_clears_empty_old(self):
        self.old.mkdir()
        self.assert_success()

    def test_locked_leftover_changes_nothing(self):
        self.failed.mkdir()
        leftover = self.failed / 'locked.txt'
        leftover.write_text('keep', encoding='ascii')
        self.assertEqual(self.run_helper(locked=leftover), 1)
        self.assert_old()
        self.assertTrue(self.new.exists())
        self.assertFalse(self.ready.exists())
        self.assertIn('Nothing was changed.', self.error_text())
        self.wait_launched(['old'])

    def test_locked_installed_folder(self):
        self.assertEqual(self.run_helper(locked=self.app / 'version.txt'), 1)
        self.assert_old()
        self.assertTrue(self.new.exists())
        self.assertFalse(self.ready.exists())
        self.assertIn('Nothing was changed.', self.error_text())
        self.wait_launched(['old'])

    def test_locked_new_folder_probe(self):
        self.assertEqual(self.run_helper(locked=self.new / 'version.txt'), 1)
        self.assert_old()
        self.assertTrue(self.new.exists())
        self.assertFalse(self.ready.exists())
        self.assertIn('Nothing was changed.', self.error_text())
        self.wait_launched(['old'])

    def test_swap_failure_restores_previous_version(self):
        self.assertEqual(self.run_helper(test_failure='swap'), 1)
        self.assert_old()
        self.assertTrue(self.ready.exists())
        self.assertIn('previous version was restored', self.error_text())
        self.wait_launched(['old'])

    def test_rollback_failure_starts_backup(self):
        self.assertEqual(self.run_helper(test_failure='rollback'), 1)
        self.assertFalse(self.app.exists())
        self.assertEqual((self.old / 'version.txt').read_text(encoding='ascii'), 'old')
        message = self.error_text()
        self.assertIn(str(self.old), message)
        self.assertIn('rename that folder back to app', message)
        self.assertTrue(self.ready.exists())
        self.wait_launched(['old'])

    def test_crash_restores_previous_version(self):
        self.write_app(self.new, 'new', marker=False)
        self.assertEqual(self.run_helper(), 1)
        self.assert_old()
        self.assertFalse(self.failed.exists())
        self.assertIn('did not start, so your previous version was restored',
                      self.error_text())
        self.wait_launched(['new', 'old'])

    def test_missing_new_executable_changes_nothing(self):
        (self.new / 'fake.cmd').unlink()
        self.assertEqual(self.run_helper(), 1)
        self.assert_old()
        self.assertTrue(self.new.exists())
        self.assertIn('Nothing was changed.', self.error_text())
        self.wait_launched(['old'])

    def test_unrecognized_backup_is_preserved(self):
        self.old.mkdir()
        data = self.old / 'unrelated.txt'
        data.write_text('keep', encoding='ascii')
        self.assertEqual(self.run_helper(), 1)
        self.assertEqual((self.app / 'version.txt').read_text(encoding='ascii'), 'old')
        self.assertEqual(data.read_text(encoding='ascii'), 'keep')
        self.assertTrue(self.new.exists())
        self.assertIn('Nothing was changed.', self.error_text())
        self.wait_launched(['old'])

    def test_app_does_not_quit(self):
        # A separate sleeper outlives a zero-second helper wait.
        sleeper = subprocess.Popen([sys.executable, '-c',
                                    'import time; time.sleep(30)'])
        try:
            self.assertEqual(self.run_helper(pid=sleeper.pid, wait_exit=0), 1)
            self.assertIsNone(sleeper.poll())
            self.assert_old()
            self.assertTrue(self.new.exists())
            self.assertIn('did not quit', self.error_text())
            self.assertFalse((self.state / 'launched.txt').exists())
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=10)

    def test_start_timeout_rolls_back(self):
        lines = [
            '@echo off',
            'echo new>>"%PHOSPHOR_UPDATE_STATE_DIR%\\launched.txt"',
            ':spin',
            'goto spin',
        ]
        (self.new / 'fake.cmd').write_bytes(('\r\n'.join(lines) + '\r\n').encode('ascii'))
        started = time.monotonic()
        self.assertEqual(self.run_helper(wait_start=3), 1)
        self.assert_old()
        self.assertFalse(self.failed.exists())
        self.assertFalse(self.new.exists())
        self.assertFalse(self.ready.exists())
        message = self.error_text()
        self.assertIn('did not finish starting within 3 seconds', message)
        self.assertIn('previous version was restored', message)
        self.wait_launched(['new', 'old'])
        self.assertLess(time.monotonic() - started, 20)


if __name__ == '__main__':
    unittest.main()
