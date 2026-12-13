"""Offline checks for release discovery and portable update preparation."""
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request
import zipfile

from phosphor.storage import app_update as u


def opener(data):
    return lambda url: io.BytesIO(data)


def asset(name, size=3, url='https://example.com/file'):
    return {'name': name, 'size': size, 'browser_download_url': url}


def release(tag='v0.94.0', **extra):
    return dict({'tag_name': tag, 'draft': False, 'prerelease': False, 'assets': []}, **extra)


class ReleaseTests(unittest.TestCase):
    def check(self, entries, **kwargs):
        return u.check(opener=opener(json.dumps(entries).encode()), **kwargs)

    def test_tag_filtering(self):
        entries = [release('v0.93.2'), release(), release('models-sam2.1-tiny-onnx-v1'),
                   release('v9.0.0', draft=True), release('v8.0.0', prerelease=True),
                   release('v1.2'), None, release('v1.2.3-beta'), release('v1.2.3.4')]
        self.assertEqual([r.tag for r in u.releases_from_json(entries)], ['v0.94.0', 'v0.93.2'])

    def test_versions(self):
        for low, high in [('0.94.0-dev', '0.94.0'), ('0.93.2', '0.93.19-dev'),
                          ('0.93.9', '0.93.10'), ('0.93.99', '0.94.0')]:
            self.assertLess(u.parse_version(low), u.parse_version(high))
        self.assertEqual(u.parse_version('v0.94.0'), (0, 94, 0, 1))
        for value in ('0.93', '0.93.2-rc1', '0.93.2\n', None):
            with self.assertRaises(ValueError):
                u.parse_version(value)

    def test_check(self):
        name = 'phosphor-0.94.0-windows-x64.zip'
        entries = [release(assets=[asset(name), asset(u.CHECKSUMS_NAME)])]
        result = self.check(entries, current='0.93.19-dev', system='win32', machine='AMD64', kind='windows')
        self.assertTrue(result.newer)
        self.assertEqual(result.asset.name, name)
        self.assertEqual(result.expected_asset, name)
        self.assertEqual(result.checksums.name, u.CHECKSUMS_NAME)
        self.assertEqual(result.kind, 'windows')
        self.assertFalse(self.check(entries, current='0.94.0').newer)
        self.assertIsNone(self.check([]).release)
        for system, machine in [('win32', 'ARM64'), ('linux', 'x86_64')]:
            self.assertIsNone(self.check(entries, system=system, machine=machine).expected_asset)
        self.assertIsNone(self.check([release()]).checksums)

    def test_malformed_fields(self):
        entries = [release(assets=[None, {}, asset('bad', -1), asset('bool', True),
                                  asset('bad-url', url='http://example.com/x'), asset('good')],
                           body='x' * 21000, name=None, html_url='ftp://x'),
                   release('v1.0.0', assets=None), {}, release('v2.0.0', draft='yes')]
        parsed = u.releases_from_json(entries)
        self.assertEqual(len(parsed), 1)
        self.assertEqual([a.name for a in parsed[0].assets], ['good'])
        self.assertEqual(len(parsed[0].notes), 20000)
        self.assertEqual(parsed[0].title, parsed[0].tag)
        self.assertEqual(parsed[0].page_url, u.RELEASE_PAGE_URL)
        self.assertEqual(u.releases_from_json({}), [])

    def test_check_failures(self):
        for data in (b'x', b'[' + b' ' * (2 * 1024 * 1024)):
            with self.assertRaises(u.UpdateError):
                u.check(opener=opener(data))
        for error in (urllib.error.HTTPError('https://x', 403, '', {}, None),
                      urllib.error.HTTPError('https://x', 429, '', {}, None)):
            with self.assertRaisesRegex(u.UpdateError, 'rate limit'):
                u.check(opener=Mock(side_effect=error))
        for error in (OSError(), TimeoutError(), urllib.error.URLError('offline')):
            with self.assertRaises(u.UpdateError):
                u.check(opener=Mock(side_effect=error))

    def test_urls_and_redirects(self):
        for url in ('https://example.com/x', 'http://127.0.0.1:8000/x', 'http://[::1]/x', 'http://localhost/x'):
            self.assertEqual(u.check_url(url), url)
        for url in ('http://example.com/x', 'ftp://example.com/x', 'https:///x'):
            with self.assertRaises(u.UpdateError):
                u.check_url(url)
        request = urllib.request.Request('https://example.com')
        with self.assertRaises(u.UpdateError):
            u.SafeRedirect().redirect_request(request, None, 302, '', {}, 'http://example.com/x')
        with patch.dict(os.environ, {u.URL_ENV: 'https://evil.example/x'}):
            self.assertEqual(u.releases_url(frozen=True), u.RELEASES_URL)
        with patch.dict(os.environ, {u.URL_ENV: 'http://127.0.0.1:9/x'}):
            self.assertEqual(u.releases_url(frozen=True), 'http://127.0.0.1:9/x')

    def test_asset_candidates(self):
        names = ('phosphor-0.94.0-macos-arm64.dmg', 'phosphor-0.94.0.dmg')
        self.assertEqual(u.asset_names('0.94.0', 'darwin', 'arm64'), names)
        self.assertEqual(u.asset_names('0.94.0', 'darwin', 'AARCH64'), names)
        result = self.check([release(assets=[asset(names[1])])], system='darwin', machine='arm64')
        self.assertEqual(result.expected_asset, names[0])
        self.assertEqual(result.asset.name, names[1])
        self.assertEqual(u.asset_name('0.94.0', 'darwin', 'arm64'), names[0])

    def test_open_url_uses_guarded_opener(self):
        context, response = Mock(), Mock()
        transport = Mock()
        transport.open.return_value = response
        with patch.object(u, 'ssl_context', return_value=context), patch.object(u.urllib.request, 'build_opener', return_value=transport) as build:
            self.assertIs(u.open_url('https://example.com/releases'), response)
        https, redirects = build.call_args.args
        self.assertIsInstance(https, urllib.request.HTTPSHandler)
        self.assertIsInstance(redirects, u.SafeRedirect)
        request = transport.open.call_args.args[0]
        self.assertEqual(request.get_header('User-agent'), 'phosphor')
        self.assertEqual(request.get_header('Accept'), 'application/vnd.github+json')
        self.assertEqual(transport.open.call_args.kwargs, {'timeout': 15})

    def test_checksums(self):
        a, b = 'a' * 64, 'b' * 64
        text = f'{a.upper()}  x\n{b} *y\n{a}  ./z\n{a}  dist/w\nbad\n{a}  clash\n{b}  clash\n{a}  clash'
        expected = {'x': a, 'y': b, 'z': a, 'w': a}
        self.assertEqual(u.parse_checksums(text), expected)
        checksums = u.Asset('SHA256SUMS', 'https://x/a', 1)
        self.assertEqual(u.fetch_checksums(checksums, opener(text.encode())), expected)
        for data in (b' ' * (64 * 1024 + 1), b'\xff'):
            with self.assertRaises(u.UpdateError):
                u.fetch_checksums(checksums, opener(data))

    def test_install_kind(self):
        self.assertEqual(u.install_kind(False, 'win32'), 'source')
        for system, kind in [('win32', 'windows'), ('darwin', 'mac'), ('linux', 'unsupported')]:
            self.assertEqual(u.install_kind(True, system), kind)

    def test_tls_mac_fallback_and_cache(self):
        context = Mock()
        context.cert_store_stats.return_value = {'x509_ca': 0}
        u.ssl_context.cache_clear()
        try:
            with patch.object(u.sys, 'platform', 'darwin'), patch.object(u.ssl, 'create_default_context', return_value=context), patch.object(u.subprocess, 'run', return_value=Mock(stdout=b'certificates')) as run:
                self.assertIs(u.ssl_context(), context)
                self.assertIs(u.ssl_context(), context)
                run.assert_called_once_with(['/usr/bin/security', 'find-certificate', '-a', '-p', '/System/Library/Keychains/SystemRootCertificates.keychain'], capture_output=True, timeout=10, check=False)
                context.load_verify_locations.assert_called_once_with(cadata='certificates')
        finally:
            u.ssl_context.cache_clear()


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = self.root/'portable'
        self.app.mkdir()
        (self.app/u.EXE_NAME).write_bytes(b'exe')

    def make_zip(self, entries=None):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            for name, contents in (entries if entries is not None else [('phosphor/phosphor.exe', b'exe'), ('phosphor/_internal/a.txt', b'a')]):
                archive.writestr(name, contents)
        return io.BytesIO(data.getvalue())

    def test_download(self):
        data = b'x' * (1024 * 1024 + 3)
        a = u.Asset('build.zip', 'https://x/a', len(data))
        digest = hashlib.sha256(data).hexdigest()
        progress = Mock()
        (self.app/a.name).write_bytes(b'old')
        path = u.download(a, self.app, digest.upper(), progress=progress, opener=opener(data))
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(u.sha256_file(path), digest)
        self.assertEqual(progress.call_count, 2)
        progress.assert_called_with(len(data), len(data))
        self.assertFalse((self.app/(a.name + '.part')).exists())

    def test_download_failures(self):
        a = u.Asset('build.zip', 'https://x/a', 3)
        for data, digest, cancel, exception in [(b'abc', '0' * 64, None, u.UpdateError),
                                               (b'ab', '0' * 64, None, u.UpdateError),
                                               (b'abcd', '0' * 64, None, u.UpdateError),
                                               (b'abc', '0' * 64, lambda: True, u.Cancelled)]:
            with self.subTest(data=data, cancel=cancel), self.assertRaises(exception):
                u.download(a, self.root, digest, cancel=cancel, opener=opener(data))
            self.assertFalse((self.root/a.name).exists())
            self.assertFalse((self.root/(a.name + '.part')).exists())
        with self.assertRaises(u.UpdateError):
            u.download(a, self.root, '0' * 64, opener=Mock(side_effect=OSError()))
        self.assertFalse((self.root/(a.name + '.part')).exists())

    def test_prepare_download_dir(self):
        folder = self.root/'downloads'
        (folder/'nested').mkdir(parents=True)
        (folder/'nested'/'old.zip').write_bytes(b'old')
        self.assertEqual(u.prepare_download_dir(folder), folder)
        self.assertEqual(list(folder.iterdir()), [])

    def test_download_disk_errors(self):
        a = u.Asset('build.zip', 'https://x/a', 3)
        real_open = Path.open

        def open_path(path, *args, **kwargs):
            if path.name.endswith('.part'):
                raise OSError(28, 'No space left on device')
            return real_open(path, *args, **kwargs)

        with patch.object(Path, 'open', open_path), self.assertRaisesRegex(u.UpdateError, 'could not be saved: No space left on device'):
            u.download(a, self.root, hashlib.sha256(b'abc').hexdigest(), opener=opener(b'abc'))
        with patch.object(u.os, 'replace', side_effect=OSError(28, 'No space left on device')), self.assertRaisesRegex(u.UpdateError, 'could not be saved'):
            u.download(a, self.root, hashlib.sha256(b'abc').hexdigest(), opener=opener(b'abc'))
        self.assertFalse((self.root/'build.zip.part').exists())

    def test_download_read_error_is_network_error(self):
        source = io.BytesIO()
        with patch.object(source, 'read', side_effect=OSError('connection lost')):
            with self.assertRaisesRegex(u.UpdateError, 'internet connection'):
                u.download(u.Asset('build.zip', 'https://x/a', 3), self.root,
                           '0' * 64, opener=lambda url: source)

    def test_good_unpack(self):
        progress = Mock()
        new = u.unpack(self.make_zip(), self.app, progress=progress)
        self.assertEqual(new, u.sibling(self.app, '.new'))
        self.assertEqual((new/u.EXE_NAME).read_bytes(), b'exe')
        self.assertEqual((new/'_internal'/'a.txt').read_bytes(), b'a')
        self.assertFalse((new/'phosphor').exists())
        self.assertFalse(u.sibling(self.app, '.update-staging').exists())
        progress.assert_called_with(2, 2)

    def test_unpack_retries_final_rename(self):
        real_replace = os.replace
        calls = []

        def replace(source, target):
            calls.append((source, target))
            if len(calls) <= 2:
                raise PermissionError('scanner has the folder open')
            return real_replace(source, target)

        with patch.object(u.os, 'replace', side_effect=replace), patch.object(u.time, 'sleep') as sleep:
            new = u.unpack(self.make_zip(), self.app)
        self.assertTrue(new.is_dir())
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls, [(u.sibling(self.app, '.update-staging')/'phosphor', new)] * 3)
        self.assertEqual(sleep.call_count, 2)
        sleep.assert_called_with(.2)

    def test_unpack_rename_retry_limit(self):
        with patch.object(u.os, 'replace', side_effect=PermissionError()) as replace, patch.object(u.time, 'sleep') as sleep:
            with self.assertRaises(u.UpdateError):
                u.unpack(self.make_zip(), self.app)
        self.assertEqual(replace.call_count, 25)
        self.assertEqual(sleep.call_count, 24)
        self.assertFalse(u.sibling(self.app, '.new').exists())

    def test_unsafe_zip_members(self):
        for name in ('phosphor/../evil.txt', '/abs.txt', 'C:/x.txt', 'phosphor\\..\\x.txt',
                     'phosphor/a.txt:evil', 'phosphor/./x', 'other/a', ''):
            with self.subTest(name=name):
                archive = self.make_zip([('phosphor/phosphor.exe', b'exe'), (name, b'evil')])
                with self.assertRaises(u.UpdateError):
                    u.unpack(archive, self.app)
                self.assertEqual(list(self.root.iterdir()), [self.app])

    def test_missing_exe_and_symlink(self):
        link = zipfile.ZipInfo('phosphor/link')
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        for entries in ([('phosphor/a.txt', b'a')], [('phosphor/phosphor.exe', b'exe'), (link, b'/outside')]):
            with self.assertRaises(u.UpdateError):
                u.unpack(self.make_zip(entries), self.app)
            self.assertEqual(list(self.root.iterdir()), [self.app])

    def test_zip_bomb_declared_size(self):
        data = bytearray(self.make_zip([('phosphor/phosphor.exe', b'a' * 100)]).getvalue())
        local = data.index(b'PK\x03\x04')
        central = data.index(b'PK\x01\x02')
        struct.pack_into('<I', data, local + 22, 1)
        struct.pack_into('<I', data, central + 24, 1)
        with self.assertRaises(u.UpdateError):
            u.unpack(io.BytesIO(data), self.app)
        self.assertEqual(list(self.root.iterdir()), [self.app])
        # Also exercise the streaming bound independently of ZipFile's CRC check.
        with self.assertRaises(u.UpdateError):
            u._BoundedWriter(io.BytesIO(), 1, [0], 1).write(b'ab')

    def test_cancel_unpack_and_space(self):
        calls = iter([False, True])
        with self.assertRaises(u.Cancelled):
            u.unpack(self.make_zip(), self.app, cancel=lambda: next(calls))
        self.assertEqual(list(self.root.iterdir()), [self.app])
        with patch.object(u.shutil, 'disk_usage', return_value=Mock(free=0)), self.assertRaisesRegex(u.UpdateError, 'MB'):
            u.unpack(self.make_zip(), self.app)
        self.assertEqual(list(self.root.iterdir()), [self.app])

    def test_leftovers(self):
        for suffix in u.SUFFIXES:
            u.sibling(self.app, suffix).mkdir()
        old = u.sibling(self.app, '.old')
        u.clear_leftovers(self.app)
        self.assertEqual(set(self.root.iterdir()), {self.app})
        old.mkdir()
        (old/'_internal').mkdir()
        u.clear_leftovers(self.app)
        self.assertFalse(old.exists())
        old.mkdir()
        (old/u.EXE_NAME).write_bytes(b'exe')
        new = u.sibling(self.app, '.new')
        new.mkdir()
        (new/'leftover').touch()
        u.unpack(self.make_zip(), self.app)
        self.assertFalse(old.exists())
        self.assertFalse((new/'leftover').exists())

    def test_is_old_copy(self):
        old = u.sibling(self.app, '.old')
        self.assertFalse(u.is_old_copy(old))
        for entry in (u.EXE_NAME, '_internal', 'README.md', 'readME.MD', None, 'notes.txt'):
            with self.subTest(entry=entry):
                old.mkdir()
                if entry == '_internal':
                    (old/entry).mkdir()
                elif entry:
                    (old/entry).touch()
                self.assertEqual(u.is_old_copy(old), entry != 'notes.txt')
                u.shutil.rmtree(old)
        old.touch()
        self.assertFalse(u.is_old_copy(old))

    def test_leftover_readme_removed_notes_preserved(self):
        old = u.sibling(self.app, '.old')
        old.mkdir()
        (old/'README.md').touch()
        u.clear_leftovers(self.app)
        self.assertFalse(old.exists())
        old.mkdir()
        (old/'notes.txt').write_text('keep', encoding='ascii')
        u.clear_leftovers(self.app)
        self.assertEqual((old/'notes.txt').read_text(encoding='ascii'), 'keep')

    def test_leftover_cannot_be_removed(self):
        old = u.sibling(self.app, '.old')
        old.mkdir()
        with patch.object(u.shutil, 'rmtree') as remove:
            with self.assertRaisesRegex(u.UpdateError, 'old update folder could not be removed'):
                u.clear_leftovers(self.app)
        remove.assert_called_once_with(old, ignore_errors=True)

    def test_leftovers_wait_for_startup_cleanup(self):
        thread = Mock()
        thread.is_alive.return_value = True
        with patch.object(u, '_cleanup_thread', thread):
            u.clear_leftovers(self.app)
        thread.join.assert_called_once_with(timeout=60)

    def test_install_problem(self):
        self.assertIsNone(u.install_problem(self.app))
        self.assertTrue(u.writable(self.app))
        self.assertEqual(list(self.app.iterdir()), [self.app/u.EXE_NAME])
        self.assertFalse(u.writable(self.root/'absent'))
        # install_problem resolves its path; compare resolved paths so an 8.3 short temp path
        # (GitHub's Windows runner: C:\Users\RUNNER~1\...) still matches.
        app, parent = self.app.resolve(), self.app.resolve().parent
        for blocked in (app, parent):
            with self.subTest(blocked=blocked.name), \
                    patch('phosphor.storage.app_update.writable', side_effect=lambda p: Path(p).resolve() != blocked):
                problem = u.install_problem(self.app)
                self.assertIsNotNone(problem)
                self.assertIn("isn't writable", problem)
                self.assertIn(str(blocked), problem)
        (self.app/u.EXE_NAME).unlink()
        self.assertIn('phosphor.exe', u.install_problem(self.app))
        self.assertIn('root', u.install_problem(Path(self.app.anchor)))

    def test_pending_and_startup(self):
        state = self.root/'state'
        token = u.new_token()
        self.assertRegex(token, r'^[0-9a-f]{32}$')
        pending = u.write_pending(state, token, '1.2.3', self.app)
        old = u.sibling(self.app, '.old')
        old.mkdir()
        (old/u.EXE_NAME).write_bytes(b'exe')
        self.assertEqual(json.loads(pending.read_text()), {'token': token, 'version': '1.2.3', 'app_dir': str(self.app)})
        result = u.startup(state, self.app, '1.2.3', frozen=True)
        self.assertEqual(result.updated_to, '1.2.3')
        self.assertTrue((state/('started-' + token)).is_file())
        self.assertFalse(pending.exists())
        self.assertIsNone(result.cleanup)
        self.assertTrue(old.exists())

    def test_startup_mismatches(self):
        state = self.root/'state'
        token = 'a' * 32
        for saved_version, saved_app, saved_token, frozen in [('other', self.app, token, True),
                                                            ('1', self.root, token, True),
                                                            ('1', self.app, '../bad', True),
                                                            ('1', self.app, token, False)]:
            pending = u.write_pending(state, saved_token, saved_version, saved_app)
            self.assertIsNone(u.startup(state, self.app, '1', frozen=frozen).updated_to)
            self.assertTrue(pending.exists())
            self.assertEqual(list(state.glob('started-*')), [])
        os.utime(pending, (time.time() - 90000,) * 2)
        u.startup(state, self.app, '1', frozen=True)
        self.assertFalse(pending.exists())
        state.joinpath('pending.json').write_text('{bad', encoding='utf-8')
        self.assertIsNone(u.startup(state, self.app, frozen=True).updated_to)

    def test_startup_error_once(self):
        error = self.root/'error.txt'
        error.write_text('problem', encoding='utf-8-sig')
        self.assertEqual(u.startup(self.root, frozen=False).error, 'problem')
        self.assertIsNone(u.startup(self.root, frozen=False).error)
        self.assertFalse(error.exists())

    def test_startup_cleanup(self):
        old = u.sibling(self.app, '.old')
        old.mkdir()
        (old/u.EXE_NAME).write_bytes(b'exe')
        result = u.startup(self.root, self.app, frozen=True)
        self.assertEqual(result.cleanup, old)
        for _ in range(500):
            if not old.exists():
                break
            time.sleep(.01)
        self.assertFalse(old.exists())

    def test_startup_cleanup_internal_only(self):
        old = u.sibling(self.app, '.old')
        (old/'_internal').mkdir(parents=True)
        result = u.startup(self.root, self.app, frozen=True)
        self.assertEqual(result.cleanup, old)
        u._cleanup_thread.join(timeout=5)
        self.assertFalse(old.exists())

    def test_discard(self):
        pending = u.write_pending(self.root, 'a' * 32, '1', self.app)
        new = u.sibling(self.app, '.new')
        new.mkdir()
        u.discard_pending(self.root, self.app)
        self.assertFalse(pending.exists())
        self.assertFalse(new.exists())


class ProcessTests(unittest.TestCase):
    def test_children_and_other_folders_excluded(self):
        import ctypes
        entries = iter([(10, 1, 'phosphor.exe'), (11, 10, 'phosphor.exe'),
                        (12, 1, 'PHOSPHOR.EXE'), (13, 1, 'phosphor.exe'),
                        (14, 1, 'python.exe'), (15, 1, 'phosphor.exe')])
        kernel = Mock()
        kernel.CreateToolhelp32Snapshot.return_value = 99

        def advance(snapshot, pointer):
            entry = next(entries, None)
            if entry is None:
                return False
            pointer._obj.th32ProcessID, pointer._obj.th32ParentProcessID, pointer._obj.szExeFile = entry
            return True

        def query(handle, flags, image, length):
            image.value = str(Path('same' if handle == 12 else 'elsewhere')/'phosphor.exe')
            return True

        kernel.Process32FirstW.side_effect = advance
        kernel.Process32NextW.side_effect = advance
        kernel.OpenProcess.side_effect = lambda rights, inherit, pid: 0 if pid == 15 else pid
        kernel.QueryFullProcessImageNameW.side_effect = query
        with patch.object(u.sys, 'platform', 'win32'), patch.object(ctypes, 'WinDLL', return_value=kernel, create=True):
            self.assertEqual(u.other_instances(Path('same'), own_pid=10), [12])
        self.assertEqual([call.args[2] for call in kernel.OpenProcess.call_args_list], [12, 13, 15])
        self.assertEqual([call.args[0] for call in kernel.CloseHandle.call_args_list], [12, 13, 99])

    @unittest.skipUnless(sys.platform == 'win32', 'Windows process API')
    def test_own_process_excluded(self):
        self.assertNotIn(os.getpid(), u.other_instances(Path(sys.executable).parent))

    def test_non_windows(self):
        with patch.object(u.sys, 'platform', 'linux'):
            self.assertEqual(u.other_instances(Path('.')), [])


if __name__ == '__main__':
    unittest.main()
