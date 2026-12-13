"""Qt-free release checks, verified downloads, and portable update preparation."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import hashlib
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from phosphor.storage.app_paths import FROZEN, USER_DIR
from phosphor.storage.build_info import VERSION

RELEASES_URL = 'https://api.github.com/repos/le10726433/phosphor/releases?per_page=100'
RELEASE_PAGE_URL = 'https://github.com/le10726433/phosphor/releases/latest'
URL_ENV = 'PHOSPHOR_UPDATE_URL'
CHECKSUMS_NAME = 'SHA256SUMS'
EXE_NAME = 'phosphor.exe'
STATE_DIR = USER_DIR/'updates'
DOWNLOAD_DIR = STATE_DIR/'downloads'
SUFFIXES = ('.new', '.new-ready', '.old', '.failed', '.update-staging')
_cleanup_thread = None
TAG_PATTERN = re.compile(r'^v(\d+)\.(\d+)\.(\d+)$')
_MISMATCH = ('The download did not match its published SHA-256 checksum, so it was deleted. '
             'Try again, or download it from the release page.')


class UpdateError(Exception):
    """A complete message suitable for the update dialog."""


class Cancelled(UpdateError):
    """The user cancelled the operation."""


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int


@dataclass(frozen=True)
class Release:
    tag: str
    version: str
    key: tuple
    title: str
    notes: str
    page_url: str
    assets: tuple

    def asset(self, name) -> 'Asset | None':
        return next((a for a in self.assets if a.name == name), None)

    @property
    def checksums(self) -> 'Asset | None':
        return self.asset(CHECKSUMS_NAME)


@dataclass(frozen=True)
class CheckResult:
    current: str
    kind: str
    release: 'Release | None'
    newer: bool
    expected_asset: 'str | None'
    asset: 'Asset | None'
    checksums: 'Asset | None'


def parse_version(text) -> tuple:
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)(-dev)?', text) if isinstance(text, str) else None
    if match is None:
        raise ValueError('Invalid phosphor version.')
    return tuple(int(v) for v in match.groups()[:3]) + (0 if match[4] else 1,)


def _loopback(host):
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url) -> str:
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.hostname and (parsed.scheme == 'https' or
                                (parsed.scheme == 'http' and _loopback(parsed.hostname))):
            return url
    except (ValueError, TypeError, AttributeError):
        pass
    raise UpdateError('The update URL is unsafe. Open the release page to download the update.')


def releases_from_json(data) -> list:
    releases = []
    if not isinstance(data, list):
        return releases
    for entry in data:
        if not isinstance(entry, dict):
            continue
        tag = entry.get('tag_name')
        if (not isinstance(tag, str) or TAG_PATTERN.fullmatch(tag) is None or
                entry.get('draft', False) is not False or entry.get('prerelease', False) is not False):
            continue
        raw_assets = entry.get('assets', [])
        if not isinstance(raw_assets, list):
            continue
        assets = []
        for a in raw_assets:
            if (not isinstance(a, dict) or not isinstance(a.get('name'), str) or
                    not a['name'] or not isinstance(a.get('browser_download_url'), str) or
                    type(a.get('size')) is not int or a['size'] < 0):
                continue
            try:
                url = check_url(a['browser_download_url'])
            except UpdateError:
                continue
            assets.append(Asset(a['name'], url, a['size']))
        try:
            page = check_url(entry.get('html_url'))
        except UpdateError:
            page = RELEASE_PAGE_URL
        title, notes = entry.get('name'), entry.get('body')
        releases.append(Release(tag, tag[1:], parse_version(tag),
                                title if isinstance(title, str) and title else tag,
                                notes[:20000] if isinstance(notes, str) else '', page, tuple(assets)))
    return sorted(releases, key=lambda r: r.key, reverse=True)


def asset_names(version, system=None, machine=None) -> tuple:
    system = sys.platform if system is None else system
    machine = (platform.machine() if machine is None else machine).lower()
    if system == 'win32' and machine in ('amd64', 'x86_64'):
        return (f'phosphor-{version}-windows-x64.zip',)
    if system == 'darwin' and machine in ('arm64', 'aarch64'):
        return (f'phosphor-{version}-macos-arm64.dmg', f'phosphor-{version}.dmg')
    return ()


def asset_name(version, system=None, machine=None) -> 'str | None':
    return next(iter(asset_names(version, system, machine)), None)


def parse_checksums(text) -> dict:
    result, conflicts = {}, set()
    for line in text.splitlines():
        match = re.fullmatch(r'([0-9a-fA-F]{64}) [ *](.+)', line)
        if match is None:
            continue
        digest, name = match.groups()
        name = name.replace('\\', '/').rsplit('/', 1)[-1]
        if not name or name in ('.', '..'):
            continue
        digest = digest.lower()
        if name in result and result[name] != digest:
            conflicts.add(name)
        result[name] = digest
    return {name: digest for name, digest in result.items() if name not in conflicts}


def install_kind(frozen=None, system=None) -> str:
    if not (FROZEN if frozen is None else frozen):
        return 'source'
    return {'win32': 'windows', 'darwin': 'mac'}.get(sys.platform if system is None else system, 'unsupported')


def releases_url(frozen=None) -> str:
    url = os.environ.get(URL_ENV) or RELEASES_URL
    if (FROZEN if frozen is None else frozen):
        try:
            parsed = urllib.parse.urlsplit(check_url(url))
            if not _loopback(parsed.hostname):
                return RELEASES_URL
        except UpdateError:
            return RELEASES_URL
    return check_url(url)


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    try:
        import certifi
    except ImportError:
        context = ssl.create_default_context()
    else:
        context = ssl.create_default_context(cafile=certifi.where())
    if sys.platform == 'darwin' and context.cert_store_stats()['x509_ca'] == 0:
        try:
            result = subprocess.run(['/usr/bin/security', 'find-certificate', '-a', '-p',
                                     '/System/Library/Keychains/SystemRootCertificates.keychain'],
                                    capture_output=True, timeout=10, check=False)
            certificates = result.stdout.decode('utf-8')
            if certificates.strip():
                context.load_verify_locations(cadata=certificates)
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            pass
    return context


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url, timeout=15):
    request = urllib.request.Request(check_url(url), headers={
        'User-Agent': 'phosphor', 'Accept': 'application/vnd.github+json'})
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_context()), SafeRedirect())
    return opener.open(request, timeout=timeout)


def _network_error(error):
    if isinstance(error, urllib.error.HTTPError) and error.code in (403, 429):
        return UpdateError("GitHub's rate limit was reached; try again in an hour.")
    return UpdateError('The update could not be downloaded. Check your internet connection and try again.')


def _read_limited(asset_url, limit, opener):
    try:
        with (opener or open_url)(check_url(asset_url)) as source:
            data = source.read(limit + 1)
        if len(data) > limit:
            raise UpdateError('The update response was too large. Download from the release page instead.')
        return data
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise _network_error(error) from error


def prepare_download_dir(folder=None) -> Path:
    folder = Path(DOWNLOAD_DIR if folder is None else folder)
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True, mode=0o700)
    return folder


def check(current=VERSION, opener=None, system=None, machine=None, kind=None) -> CheckResult:
    try:
        data = json.loads(_read_limited(releases_url(), 2 * 1024 * 1024, opener))
    except (ValueError, UnicodeError) as error:
        raise UpdateError('GitHub returned an invalid release list. Try again later.') from error
    releases = releases_from_json(data)
    release = releases[0] if releases else None
    candidates = asset_names(release.version, system, machine) if release else ()
    asset = next((release.asset(n) for n in candidates if release.asset(n) is not None), None)
    return CheckResult(current, install_kind() if kind is None else kind, release,
                       release.key > parse_version(current) if release else False,
                       next(iter(candidates), None), asset, release.checksums if release else None)


def fetch_checksums(asset, opener=None) -> dict:
    try:
        return parse_checksums(_read_limited(asset.url, 64 * 1024, opener).decode('utf-8-sig'))
    except UnicodeError as error:
        raise UpdateError('The published checksums could not be read. Use the release page instead.') from error


def download(asset, folder, sha256, progress=None, cancel=None, opener=None) -> Path:
    folder = Path(folder)
    if not asset.name or asset.name in ('.', '..') or any(c in asset.name for c in '/\\:\0'):
        raise UpdateError('The download has an unsafe file name. Use the release page instead.')
    path = folder/asset.name
    part = folder/(asset.name + '.part')
    try:
        folder.mkdir(parents=True, exist_ok=True)
        digest, size = hashlib.sha256(), 0
        try:
            source = (opener or open_url)(check_url(asset.url))
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            raise _network_error(error) from error
        with source, part.open('wb') as target:
            while True:
                if cancel is not None and cancel():
                    raise Cancelled('The update download was cancelled.')
                try:
                    chunk = source.read(1024 * 1024)
                except (urllib.error.URLError, OSError, TimeoutError) as error:
                    raise _network_error(error) from error
                if not chunk:
                    break
                size += len(chunk)
                if size > asset.size:
                    raise UpdateError(_MISMATCH)
                target.write(chunk)
                digest.update(chunk)
                if progress is not None:
                    progress(size, asset.size)
        if size != asset.size or digest.hexdigest() != sha256.lower():
            raise UpdateError(_MISMATCH)
        os.replace(part, path)
        return path
    except OSError as error:
        raise UpdateError(f'The update could not be saved: {error.strerror or str(error)}. '
                          'Free some disk space and try again.') from error
    finally:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass


def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def frozen_app_dir() -> Path:
    return Path(sys.executable).resolve().parent


def sibling(app_dir, suffix) -> Path:
    if suffix not in SUFFIXES:
        raise ValueError('Unknown update folder suffix.')
    app_dir = Path(app_dir)
    return app_dir.with_name(app_dir.name + suffix)


def writable(folder) -> bool:
    probe = Path(folder)/('.phosphor-write-test-' + new_token())
    try:
        fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        probe.unlink()
        return True
    except OSError:
        return False


def install_problem(app_dir) -> 'str | None':
    app_dir = Path(app_dir).resolve()
    if app_dir == app_dir.parent:
        return 'phosphor cannot replace a filesystem root. Download from the release page instead.'
    if not (app_dir/EXE_NAME).is_file():
        return 'This folder does not contain phosphor.exe. Download from the release page instead.'
    for folder in (app_dir, app_dir.parent):
        if not writable(folder):
            return (f"phosphor can't replace its own folder ({folder}) because it isn't writable. "
                    'Download the new version from the release page instead.')
    return None


def is_old_copy(path) -> bool:
    path = Path(path)
    return (path.is_dir() and
            ((path/EXE_NAME).is_file() or (path/'_internal').is_dir() or
             all(entry.name.lower() == 'readme.md' for entry in path.iterdir())))


def clear_leftovers(app_dir) -> None:
    if _cleanup_thread is not None and _cleanup_thread.is_alive():
        _cleanup_thread.join(timeout=60)
    for suffix in SUFFIXES:
        path = sibling(app_dir, suffix)
        if suffix == '.old' and not is_old_copy(path):
            continue
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            if path.exists():
                raise UpdateError(f'An old update folder could not be removed ({path}). Close any windows showing it and try again.')


class _BoundedWriter:
    def __init__(self, target, size, total, budget):
        self.target, self.size, self.total, self.budget = target, size, total, budget
        self.done = 0

    def write(self, data):
        self.done += len(data)
        self.total[0] += len(data)
        if self.done > self.size or self.total[0] > self.budget:
            raise UpdateError("The download isn't a phosphor Windows build: oversized zip member.")
        return self.target.write(data)


def unpack(zip_path, app_dir, progress=None, cancel=None) -> Path:
    app_dir = Path(app_dir)
    staging, new = sibling(app_dir, '.update-staging'), sibling(app_dir, '.new')
    try:
        clear_leftovers(app_dir)
        with zipfile.ZipFile(zip_path) as archive:
            members = archive.infolist()
            for info in members:
                name = info.orig_filename
                parts = name.rstrip('/').split('/')
                if (not name or '\0' in name or '\\' in name or ':' in name or
                        name.startswith('/') or any(p in ('', '.', '..') for p in parts) or
                        parts[0] != 'phosphor' or
                        (info.external_attr >> 16) & 0o170000 == 0o120000):
                    raise UpdateError("The download isn't a phosphor Windows build: unsafe zip member.")
            if not any(i.filename == 'phosphor/' + EXE_NAME and not i.is_dir() for i in members):
                raise UpdateError("The download isn't a phosphor Windows build: phosphor.exe is missing.")
            budget = sum(i.file_size for i in members)
            needed = int(budget * 1.1) + 50 * 1024 * 1024
            if shutil.disk_usage(app_dir.parent).free < needed:
                raise UpdateError(f'The update needs at least {needed / 1024**2:.1f} MB free beside the app. Free space and try again.')
            staging.mkdir()
            total = [0]
            for index, info in enumerate(members):
                if cancel is not None and cancel():
                    raise Cancelled('The update installation was cancelled.')
                target = staging/info.filename
                if not target.resolve().is_relative_to(staging.resolve()):
                    raise UpdateError("The download isn't a phosphor Windows build: unsafe destination.")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as source, target.open('wb') as output:
                        writer = _BoundedWriter(output, info.file_size, total, budget)
                        shutil.copyfileobj(source, writer, 1024 * 1024)
                        if writer.done != info.file_size:
                            raise UpdateError("The download isn't a phosphor Windows build: truncated zip member.")
                if progress is not None:
                    progress(index + 1, len(members))
            for attempt in range(25):
                try:
                    os.replace(staging/'phosphor', new)
                    break
                except PermissionError:
                    if attempt == 24:
                        raise
                    time.sleep(.2)
        return new
    except BaseException as error:
        shutil.rmtree(new, ignore_errors=True)
        if isinstance(error, (OSError, zipfile.BadZipFile, RuntimeError, EOFError)):
            raise UpdateError("The download isn't a phosphor Windows build: it could not be unpacked. Download it again.") from error
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _folder_key(path):
    return os.path.normcase(os.path.realpath(path))


def other_instances(app_dir, own_pid=None) -> list:
    if sys.platform != 'win32':
        return []
    import ctypes
    from ctypes import wintypes as w

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [('dwSize', w.DWORD), ('cntUsage', w.DWORD), ('th32ProcessID', w.DWORD),
                    ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', w.DWORD),
                    ('cntThreads', w.DWORD), ('th32ParentProcessID', w.DWORD),
                    ('pcPriClassBase', w.LONG), ('dwFlags', w.DWORD), ('szExeFile', w.WCHAR * 260)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    signatures = {
        'CreateToolhelp32Snapshot': ([w.DWORD, w.DWORD], w.HANDLE),
        'Process32FirstW': ([w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)], w.BOOL),
        'Process32NextW': ([w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)], w.BOOL),
        'OpenProcess': ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
        'QueryFullProcessImageNameW': ([w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)], w.BOOL),
        'CloseHandle': ([w.HANDLE], w.BOOL)}
    for name, (args, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, result
    own_pid = os.getpid() if own_pid is None else own_pid
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        return []
    found = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if (entry.th32ProcessID != own_pid and entry.th32ParentProcessID != own_pid and
                    entry.szExeFile.lower() == EXE_NAME):
                handle = kernel.OpenProcess(0x1000, False, entry.th32ProcessID)
                if handle:
                    try:
                        image, length = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
                        if kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(length)):
                            if _folder_key(Path(image.value).parent) == _folder_key(app_dir):
                                found.append(entry.th32ProcessID)
                    finally:
                        kernel.CloseHandle(handle)
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return found


def new_token() -> str:
    return secrets.token_hex(16)


def write_pending(state_dir, token, version, app_dir) -> Path:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    pending = state_dir/'pending.json'
    temp = state_dir/('pending-' + new_token() + '.tmp')
    try:
        temp.write_text(json.dumps({'token': token, 'version': version, 'app_dir': str(app_dir)}), encoding='utf-8')
        os.replace(temp, pending)
    finally:
        temp.unlink(missing_ok=True)
    return pending


def discard_pending(state_dir, app_dir) -> None:
    (Path(state_dir)/'pending.json').unlink(missing_ok=True)
    shutil.rmtree(sibling(app_dir, '.new'), ignore_errors=True)


@dataclass(frozen=True)
class StartupResult:
    error: 'str | None'
    updated_to: 'str | None'
    cleanup: 'Path | None'


def startup(state_dir=None, app_dir=None, version=VERSION, frozen=None) -> StartupResult:
    global _cleanup_thread
    state_dir = Path(STATE_DIR if state_dir is None else state_dir)
    frozen = FROZEN if frozen is None else frozen
    app_dir = frozen_app_dir() if frozen and app_dir is None else app_dir
    error, updated, cleanup = None, None, None
    try:
        error_file = state_dir/'error.txt'
        if error_file.exists():
            with error_file.open(encoding='utf-8-sig', errors='replace') as source:
                error = source.read(4000)
            error_file.unlink()
    except OSError:
        pass
    if frozen and app_dir is not None:
        pending = state_dir/'pending.json'
        try:
            if pending.exists():
                try:
                    data = json.loads(pending.read_text(encoding='utf-8'))
                    token = data.get('token') if isinstance(data, dict) else None
                    matches = (isinstance(token, str) and re.fullmatch('[0-9a-f]{32}', token) and
                               isinstance(data.get('app_dir'), str) and
                               os.path.normcase(os.path.abspath(data['app_dir'])) ==
                               os.path.normcase(os.path.abspath(app_dir)) and data.get('version') == version)
                except (ValueError, UnicodeError):
                    matches = False
                if matches:
                    (state_dir/f'started-{token}').write_text('', encoding='utf-8')
                    pending.unlink()
                    updated = version
                elif time.time() - pending.stat().st_mtime > 86400:
                    pending.unlink()
        except OSError:
            pass
        try:
            old = sibling(app_dir, '.old')
            if updated is None and is_old_copy(old):
                _cleanup_thread = threading.Thread(target=shutil.rmtree, args=(old,), kwargs={'ignore_errors': True}, daemon=True)
                _cleanup_thread.start()
                cleanup = old
        except (OSError, RuntimeError):
            pass
    return StartupResult(error, updated, cleanup)
