"""Loopback GitHub release fixture, also usable with a copied packaged app."""
import _path  # noqa: F401
import argparse
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.parse import unquote, urlsplit
import zipfile


class FakeReleases:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.chunk_delay = 0
        self.payload_size = 32
        self.server = None
        self.thread = None
        self.url = None
        self.releases = []
        self.files = {}
        self._scenario = ('newer', '99.0.0', 'windows')

    def serve(self):
        fixture = self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                route = unquote(urlsplit(self.path).path)
                if route == '/releases':
                    data = json.dumps(fixture.releases).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                path = fixture.files.get(route)
                if path is None:
                    self.send_error(404); return
                self.send_response(200)
                self.send_header('Content-Type', 'application/octet-stream')
                self.send_header('Content-Length', str(path.stat().st_size))
                self.end_headers()
                try:
                    with path.open('rb') as stream:
                        while chunk := stream.read(64 * 1024):
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            if fixture.chunk_delay: time.sleep(fixture.chunk_delay)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = f'http://127.0.0.1:{self.server.server_port}/releases'
        self.set_scenario(*self._scenario)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self.url

    def stop(self):
        if self.server:
            self.server.shutdown(); self.server.server_close()
            self.thread.join(timeout=5)
            self.server = None

    def _release(self, tag, paths=(), **flags):
        base = self.url.removesuffix('/releases') if self.url else ''
        assets = []
        for path in paths:
            route = '/assets/' + path.name
            self.files[route] = path
            assets.append(dict(name=path.name, size=path.stat().st_size, browser_download_url=base + route))
        return dict(tag_name=tag, name=tag, body='## Test release\n\nA small **verified update** fixture.',
                    draft=flags.get('draft', False), prerelease=flags.get('prerelease', False),
                    html_url='https://github.com/le10726433/phosphor/releases/tag/' + tag, assets=assets)

    def _publish(self, name, version, payload):
        self.files = {}
        checksum = self.root / 'SHA256SUMS'
        digest = hashlib.sha256(payload.read_bytes()).hexdigest()
        checksum.write_text(f'{"0" * 64 if name == "mismatch" else digest}  {payload.name}\n', encoding='utf-8')
        paths = [payload] if name == 'missing_checksums' else [payload, checksum]
        current = self._release('v' + version, paths)
        older = self._release('v0.0.1', paths)
        model = self._release('models-sam2.1-tiny-onnx-v1')
        self.releases = ([older, model] if name == 'up_to_date' else
                         [current, older, self._release('v100.0.0', draft=True),
                          self._release('v101.0.0', prerelease=True), model])

    def set_scenario(self, name, version='99.0.0', payload_kind='windows'):
        if name not in ('up_to_date', 'newer', 'mismatch', 'missing_checksums'):
            raise ValueError(name)
        self._scenario = (name, version, payload_kind)
        if payload_kind == 'windows':
            payload = self.root / f'phosphor-{version}-windows-x64.zip'
            with zipfile.ZipFile(payload, 'w') as archive:
                archive.writestr('phosphor/phosphor.exe', b'fake exe')
                archive.writestr('phosphor/_internal/readme.txt', os.urandom(self.payload_size))
        elif payload_kind == 'mac':
            payload = self.root / f'phosphor-{version}-macos-arm64.dmg'
            payload.write_bytes(os.urandom(self.payload_size))
        else:
            raise ValueError(payload_kind)
        self._publish(name, version, payload)

    def serve_zip(self, path):
        path = Path(path).resolve()
        match = re.fullmatch(r'phosphor-(\d+\.\d+\.\d+)-windows-x64\.zip', path.name)
        if not match: raise ValueError('Expected phosphor-<version>-windows-x64.zip')
        if not self.server: self.serve()
        self._publish('newer', match[1], path)
        return self.url


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario', choices=('up_to_date', 'newer', 'mismatch', 'missing_checksums'), default='newer')
    parser.add_argument('--version', default='99.0.0')
    parser.add_argument('--zip', type=Path)
    parser.add_argument('--kind', choices=('windows', 'mac'), default='windows')
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='phosphor-releases-') as root:
        server = FakeReleases(root)
        try:
            server.serve()
            if options.zip: server.serve_zip(options.zip)
            else: server.set_scenario(options.scenario, options.version, options.kind)
            print(f'PHOSPHOR_UPDATE_URL={server.url}', flush=True)
            while True: time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            server.stop()


if __name__ == '__main__':
    main()
