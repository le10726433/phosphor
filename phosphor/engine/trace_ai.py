"""Optional AI pack for the Video Tracer (Smart select, Smart track).

SAM 2.1-tiny ONNX graphs under ONNX Runtime; nothing here is needed to read or play traces.
"""
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import ssl
import threading
import time
import urllib.request
from urllib.parse import urlparse

import cv2
import numpy as np

from phosphor.storage.app_paths import ASSETS_DIR, USER_DIR
from phosphor.engine.trace_track import TrackCancelled, combine


@dataclass(frozen=True)
class ModelFile:
    path: str
    asset: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelPart:
    files: tuple

    def url(self, file):
        base = os.environ.get('PHOSPHOR_AI_MODEL_URL') or MODEL_BASE_URL
        return base.rstrip('/') + '/' + file.asset


PACK_ID = 'sam2.1-tiny-v2'
SESSION_INT8_ACCURACY = ('session.qdq_matmulnbits_accuracy_level', '1')  # fp32 compute for int8 weights.
# The release and its NOTICE are described in planning/video-trace.md.
MODEL_BASE_URL = 'https://github.com/le10726433/phosphor/releases/download/models-sam2.1-tiny-onnx-v1/'
PARTS = {
    'select': ModelPart((
        ModelFile('constants.json', 'select-int8-constants.json', 13857, '2f665c8f473fb85462f9abdd6480bdd587473f0cc8823d9eec522acfa0326fe4'),
        ModelFile('vision_encoder.onnx', 'select-int8-vision_encoder.onnx', 57389145, 'a5c5b2f247ef3218f5435e923508d8262374abebddc89c680860ba340fed1be9'),
        ModelFile('mask_decoder.onnx', 'select-int8-mask_decoder.onnx', 9111946, '26fdfd633a84cc55c2550cf5f7ebea4efe41b3ca00070634950f5b74bd2e0042'),
    )),
    'track-half': ModelPart((
        ModelFile('constants.json', 'track-fp16-constants.json', 13853, 'd8b951b2e44728ce6cc7e0e2a44df081cd2fc45a211c72760deb89bd31615375'),
        ModelFile('vision_encoder.onnx', 'track-fp16-vision_encoder.onnx', 58650947, 'da029b2d0e5939680a38bc77dc3be7cbcce03d1f7c7ca9bac6d4e4547f6a4de6'),
        ModelFile('mask_decoder.onnx', 'track-fp16-mask_decoder.onnx', 9525214, 'd7964e28393a7d8757ada0523639562c97721ba1181ff13b5b7e382ea2df449a'),
        ModelFile('memory_encoder.onnx', 'track-fp16-memory_encoder.onnx', 2934560, '9b52f3e8648929b00574be06c2855453e2a1b41380bd30c9f56db1e4df3f3881'),
        ModelFile('memory_attention.onnx', 'track-fp16-memory_attention.onnx', 13084956, '284c0831116ac25840fc2f0c802bb0a89f9a9f51ed3bc5507a64086f502f8164'),
        ModelFile('pointer_tpos.onnx', 'track-fp16-pointer_tpos.onnx', 34397, 'd331f2b6b25c3427dcd8aa79c161fc6f89c0d7d7cfae729d109dcee3d1a0cb2a'),
    )),
    'track-full': ModelPart((
        ModelFile('constants.json', 'track-fp32-constants.json', 13853, '1666898c380294a35b041d4695dc3f7970d99085058c8ecbc44220eb3ac6aa1c'),
        ModelFile('vision_encoder.onnx', 'track-fp32-vision_encoder.onnx', 116638645, '8313b8a03fd9cf0ca1d1642671d65e1ec1dfef927c7a6986e3063693211f8444'),
        ModelFile('mask_decoder.onnx', 'track-fp32-mask_decoder.onnx', 18762458, '6705fc8d808080c603a96bbe0c46c9b563ab14f3190d7582e0c5787179bbabb3'),
        ModelFile('memory_encoder.onnx', 'track-fp32-memory_encoder.onnx', 5825811, '300c6001bcf8b31580748b58b5a0b78aab36bb6667eeabde193adb50a78fc6fb'),
        ModelFile('memory_attention.onnx', 'track-fp32-memory_attention.onnx', 25920465, 'b72d6378dc534313a2080f11ead1be33253adfa0a9c89e6be2edb55ea32f9984'),
        ModelFile('pointer_tpos.onnx', 'track-fp32-pointer_tpos.onnx', 67104, 'aa4c517647e2db4f21909135077517d72c01604bcc01392839fad96812a875cc'),
    )),
}
PART_BYTES = {name: sum(f.size for f in part.files) for name, part in PARTS.items()}
DOWNLOAD_BYTES = sum(PART_BYTES.values())
PRECISIONS = ('half', 'full')


def model_host():
    url = os.environ.get('PHOSPHOR_AI_MODEL_URL') or MODEL_BASE_URL
    parsed = urlparse(url)
    if parsed.scheme == 'file':
        return 'this computer'
    if url == MODEL_BASE_URL or url.rstrip('/') == MODEL_BASE_URL.rstrip('/'):
        return 'GitHub (le10726433/phosphor releases)'
    return parsed.netloc


def track_part(precision):
    if precision not in PRECISIONS:
        raise ValueError(f'Unknown precision: {precision}')
    return 'track-' + precision


def tracker_precision(tracker):
    return {'sam2-half': 'half', 'sam2-full': 'full'}.get(tracker)


def default_precision():
    return 'half' if providers()[0] == 'DmlExecutionProvider' else 'full'


LICENSE_PATH = ASSETS_DIR/'ai'/'sam2-license.txt'


def license_text():
    return LICENSE_PATH.read_text(encoding='utf-8')


@lru_cache(maxsize=1)
def _runtime():
    try:
        return importlib.import_module('onnxruntime'), ''
    except Exception as error:
        return None, str(error)


def runtime():
    return _runtime()[0]


def runtime_error():
    return _runtime()[1]


def runtime_available():
    return runtime() is not None


def providers():
    forced = {'cpu': 'CPUExecutionProvider', 'dml': 'DmlExecutionProvider',
              'coreml': 'CoreMLExecutionProvider'}.get(os.environ.get('PHOSPHOR_AI_PROVIDER'))
    if forced:
        return [forced] if forced == 'CPUExecutionProvider' else [forced, 'CPUExecutionProvider']
    rt = runtime()
    if rt is not None and 'DmlExecutionProvider' in rt.get_available_providers():
        return ['DmlExecutionProvider', 'CPUExecutionProvider']
    return ['CPUExecutionProvider']


def pack_dir(root=None):
    if root is None:
        root = os.environ.get('PHOSPHOR_AI_MODELS') or USER_DIR/'ai-models'
    return Path(root)/PACK_ID


def _verified(part):
    return {'pack': PACK_ID, 'part': part,
            'files': {f.path: f.sha256 for f in PARTS[part].files}}


def installed(parts=('select',), root=None):
    for name in parts:
        folder = pack_dir(root)/name
        try:
            if (json.loads((folder/'verified.json').read_text(encoding='utf-8')) != _verified(name)
                    or not all((folder/f.path).is_file() and (folder/f.path).stat().st_size == f.size
                               for f in PARTS[name].files)):
                return False
        except (OSError, ValueError):
            return False
    return True


class DownloadCancelled(Exception):
    """The model download was stopped."""


_download_lock = threading.Lock()
_jobs_lock = threading.Lock()
_downloads = {}


class DownloadJob:
    """A pack download whose lifetime is independent of any editor window."""
    def __init__(self, folder, parts):
        self._folder = folder
        self.parts = tuple(parts)
        self._cancel = threading.Event()
        self._done = threading.Event()
        self._lock = threading.Lock()
        self.error = None
        self._progress = (0, sum(PART_BYTES[p] for p in self.parts if not installed((p,), folder.parent)))
        self._thread = threading.Thread(target=self._run, daemon=True)

    def cancel(self):
        self._cancel.set()

    @property
    def done(self):
        return self._done.is_set()

    @property
    def running(self):
        return not self.done and not self._cancel.is_set()

    def progress(self):
        with self._lock:
            return self._progress

    def _report(self, done, total):
        with self._lock:
            self._progress = done, total

    def _run(self):
        try:
            # A cancelled job may still be inside a network read. Never share its .part.
            with _download_lock:
                if self._cancel.is_set():
                    raise DownloadCancelled()
                download(self.parts, self._folder.parent, progress=self._report, cancel=self._cancel.is_set)
        except Exception as error:
            self.error = error
        finally:
            self._done.set()


def start_download(parts, root=None):
    folder = pack_dir(root).resolve()
    with _jobs_lock:
        job = _downloads.get(folder)
        if job is not None and job.running and not set(parts).issubset(job.parts):
            raise ValueError('Another AI model download is running; wait for it to finish.')
        if job is None or not job.running:
            job = DownloadJob(folder, parts)
            _downloads[folder] = job
            job._thread.start()
        return job


def current_download(root=None):
    with _jobs_lock:
        job = _downloads.get(pack_dir(root).resolve())
        return job if job is not None and job.running else None


def _rename(source, target):
    for attempt in range(20):
        try:
            return source.rename(target)
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(.1)


def _open(url):
    try:
        import certifi
    except ImportError:
        context = ssl.create_default_context()
    else:
        context = ssl.create_default_context(cafile=certifi.where())
    return urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'phosphor'}),
                                  timeout=30, context=context)


def download(parts, root=None, progress=None, cancel=None, opener=None):
    parts = tuple(dict.fromkeys(parts))
    needed = [p for p in parts if not installed((p,), root)]
    total = sum(sum(f.size for f in PARTS[p].files) for p in needed)
    done = 0
    for name in needed:
        folder = pack_dir(root)/name
        staging = folder.with_name(name + '.part')
        if staging.exists():
            shutil.rmtree(staging)
        try:
            staging.mkdir(parents=True)
            part = PARTS[name]
            for file in part.files:
                path = staging/file.path
                path.parent.mkdir(parents=True, exist_ok=True)
                digest, size = hashlib.sha256(), 0
                error = f'{name}/{file.path} failed verification; nothing was installed.'
                with (opener or _open)(part.url(file)) as source, path.open('wb') as target:
                    while True:
                        if cancel is not None and cancel():
                            raise DownloadCancelled()
                        chunk = source.read(2**20)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > file.size:
                            raise ValueError(error)
                        target.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        if progress is not None:
                            progress(done, total)
                if size != file.size or digest.hexdigest() != file.sha256:
                    raise ValueError(error)
            (staging/'verified.json').write_text(json.dumps(_verified(name)), encoding='utf-8')
            old = folder.with_name(name + '.old')
            if old.exists():
                shutil.rmtree(old)
            replacing = folder.exists()
            if replacing:
                try:
                    _rename(folder, old)
                except OSError as error:
                    raise ValueError('The AI models are in use; close the Video Tracer and try again.') from error
            try:
                _rename(staging, folder)
            except BaseException:
                if replacing:
                    _rename(old, folder)
                raise
            if replacing:
                shutil.rmtree(old, ignore_errors=True)
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging)
            raise


def remove(root=None):
    folder = pack_dir(root)
    if folder.exists():
        shutil.rmtree(folder)
    old = folder.with_name(PACK_ID + '.old')
    if old.exists():
        shutil.rmtree(old)


class Segmenter:
    def __init__(self, root=None, threads=None):
        if runtime() is None:
            raise RuntimeError('ONNX Runtime is not installed.')
        self.folder = pack_dir(root)
        self.threads = threads or min(8, max(1, (os.cpu_count() or 2)//2))
        self.provider = None
        self._cpu = False
        self._parts = {}
        self._features = OrderedDict()
        self._lock = threading.Lock()

    def loaded(self, part):
        with self._lock:
            return part in self._parts

    def load(self, part):
        with self._lock:
            self._part(part)

    def _part(self, name):
        # Caller holds the graph lock, including during session creation.
        if name in self._parts:
            return self._parts[name]
        if not installed((name,), self.folder.parent):
            raise ValueError(f'The AI model part {name} is not installed or is incomplete.')
        rt = runtime()
        folder = self.folder/name
        c = json.loads((folder/'constants.json').read_text(encoding='utf-8'))
        p = dict(size=c['image_size'], mean=np.array(c['image_mean'], np.float32).reshape(1, 3, 1, 1),
                 std=np.array(c['image_std'], np.float32).reshape(1, 3, 1, 1),
                 tpe=np.array(c['memory_temporal_positional_encoding'], np.float32), sessions={})
        chosen = ['CPUExecutionProvider'] if self._cpu else providers()
        def sessions(chosen):
            so = rt.SessionOptions()
            so.intra_op_num_threads = self.threads
            so.inter_op_num_threads = 1
            so.add_session_config_entry('session.intra_op.allow_spinning', '0')
            # Recent ONNX Runtime CPU builds fuse the select graphs' weight-only int8 MatMuls and by default
            # compute them with int8 activations (first-click IoU 0.79 -> 0.76 on DAVIS); 1 keeps fp32 compute.
            so.add_session_config_entry(SESSION_INT8_ACCURACY[0], SESSION_INT8_ACCURACY[1])
            so.log_severity_level = 3  # Errors only: graph-optimizer warnings are not the user's concern.
            so.graph_optimization_level = rt.GraphOptimizationLevel.ORT_ENABLE_ALL
            if chosen[0] == 'DmlExecutionProvider':
                so.enable_mem_pattern = False
                so.execution_mode = rt.ExecutionMode.ORT_SEQUENTIAL
            return {Path(f.path).stem: rt.InferenceSession(str(folder/f.path), so, providers=chosen)
                    for f in PARTS[name].files if f.path.endswith('.onnx')}
        try:
            p['sessions'] = sessions(chosen)
        except Exception:
            chosen = ['CPUExecutionProvider']
            self._cpu = True
            p['sessions'] = sessions(chosen)
        self.provider = p['sessions']['vision_encoder'].get_providers()[0]
        p['F'] = p['size']//16
        if name.startswith('track-'):
            shape = next(i.shape for i in p['sessions']['memory_attention'].get_inputs() if i.name == 'memory')
            p['slots'] = (shape[0]-64)//(p['F']**2)
        self._parts[name] = p
        return p

    def _run(self, p, graph, **inputs):
        return p['sessions'][graph].run(None, inputs)

    def _encode(self, p, rgb):
        img = cv2.resize(rgb, (p['size'], p['size']), interpolation=cv2.INTER_LINEAR).astype(np.float32)/255.
        x = (img.transpose(2, 0, 1)[None] - p['mean'])/p['std']
        return dict(zip(('feats0', 'feats1', 'feats2', 'feats2_no_mem', 'pos'),
                        self._run(p, 'vision_encoder', pixel_values=x.astype(np.float32))))

    def _decode(self, p, f, cond, points, labels):
        return dict(zip(('low', 'high', 'iou', 'score', 'ptr'), self._run(
            p, 'mask_decoder', feats0=f['feats0'], feats1=f['feats1'], feats2_cond=cond,
            input_points=np.asarray(points, np.float32).reshape(1, 1, -1, 2),
            input_labels=np.asarray(labels, np.int32).reshape(1, 1, -1))))

    def _memory(self, p, f, high, score, binarize):
        return self._run(p, 'memory_encoder', feats2=f['feats2'], high_res_mask=high.astype(np.float32),
                         object_score_logits=np.asarray(score, np.float32).reshape(1, 1),
                         binarize=np.array(binarize, np.float32))

    @staticmethod
    def _mask(high, shape):
        h, w = shape
        return cv2.resize(high[0, 0], (w, h), interpolation=cv2.INTER_LINEAR) > 0

    def select(self, rgb, points, frame_key=None):
        if not len(points):
            raise ValueError('Smart select needs at least one point.')
        with self._lock:
            p = self._part('select')
            f = self._features.get(frame_key) if frame_key is not None else None
            if f is None:
                f = self._encode(p, rgb)
            if frame_key is not None:
                self._features[frame_key] = f
                self._features.move_to_end(frame_key)
                while len(self._features) > 2:
                    self._features.popitem(last=False)
            h, w = rgb.shape[:2]
            pts = [[x*p['size']/w, y*p['size']/h] for x, y, positive in points]
            o = self._decode(p, f, f['feats2_no_mem'], pts, [int(bool(v)) for x, y, v in points])
            return self._mask(o['high'], (h, w))

    def forget(self):
        with self._lock:
            self._features.clear()

    def _walk(self, rgb_at, key, mask, stop, step, check, part='track-full'):
        check()
        rgb = rgb_at(key)
        with self._lock:
            p = self._part(part)
            h, w = mask.shape
            f = self._encode(p, rgb)
            big = cv2.resize(mask.astype(np.uint8), (p['size'], p['size']), interpolation=cv2.INTER_NEAREST)
            logits = (big.astype(np.float32)*20.-10.)[None, None]
            if mask.any():
                ys, xs = np.nonzero(mask)
                dist = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5)
                y, x = np.unravel_index(np.argmax(dist), dist.shape)
                points = [[xx*p['size']/w, yy*p['size']/h]
                          for xx, yy in ((xs.min(), ys.min()), (xs.max(), ys.max()), (x, y))]
                labels = [2, 3, 1]
            else:
                points, labels = [[0., 0.]], [-1]
            o = self._decode(p, f, f['feats2_no_mem'], points, labels)
            tokens, pos = self._memory(p, f, logits, 10. if mask.any() else -10., 1.)
            mem = {0: (tokens, pos, o['ptr'].reshape(256))}
        max_ptr = min(1 + len(range(key+step, stop, step)), 16)
        for t, index in enumerate(range(key+step, stop, step), 1):
            check()
            rgb = rgb_at(index)
            with self._lock:
                f = self._encode(p, rgb)
                blocks = [mem[0][0]]
                poss = [mem[0][1] + p['tpe'][p['slots']-1].reshape(1, 1, 64)]
                for d in range(1, p['slots']):
                    if t-d in mem and t-d != 0:
                        blocks.append(mem[t-d][0])
                        poss.append(mem[t-d][1] + p['tpe'][d-1].reshape(1, 1, 64))
                while len(blocks) < p['slots']:
                    blocks.append(blocks[-1])
                    poss.append(poss[-1])
                ptrs = [(t, mem[0][2])] + [(d, mem[t-d][2]) for d in range(1, max_ptr)
                                                         if t-d in mem and t-d != 0]
                diffs = np.array([d for d, ptr in ptrs], np.float32)/max(1, max_ptr-1)
                diffs = np.concatenate([diffs, np.repeat(diffs[-1:], 16-len(diffs))])
                vec = np.stack([ptr for d, ptr in ptrs])
                vec = np.concatenate([vec, np.repeat(vec[-1:], 16-len(vec), axis=0)])
                ppos = self._run(p, 'pointer_tpos', normalized_diffs=diffs)[0][:len(ptrs)]
                ppos = np.concatenate([ppos, np.repeat(ppos[-1:], 16-len(ppos), axis=0)])
                memory = np.concatenate(blocks + [vec.reshape(64, 1, 64)])
                memory_pos = np.concatenate(poss + [np.repeat(ppos, 4, axis=0).reshape(64, 1, 64)])
                F2 = p['F']**2
                cond = self._run(p, 'memory_attention',
                                 current_vision_features=f['feats2'].reshape(1, 256, F2).transpose(2, 0, 1).copy(),
                                 current_vision_position_embeddings=f['pos'].reshape(1, 256, F2).transpose(2, 0, 1).copy(),
                                 memory=memory.astype(np.float32), memory_pos=memory_pos.astype(np.float32))[0]
                o = self._decode(p, f, cond, [[0., 0.]], [-1])
                tokens, pos = self._memory(p, f, o['high'], o['score'], 0.)
                mem[t] = tokens, pos, o['ptr'].reshape(256)
                for k in list(mem):
                    if k != 0 and k < t-16:
                        del mem[k]
                result = self._mask(o['high'], (h, w))
                confidence = 0. if o['score'].ravel()[0] <= 0 else float(np.clip(o['iou'].ravel()[0], 0, 1))
            yield index, result, confidence

    def tracker(self, part):
        if part not in ('track-half', 'track-full'):
            raise ValueError(f'Unknown tracking part: {part}')
        from types import SimpleNamespace
        from functools import partial
        return SimpleNamespace(track_segment=partial(self.track_segment, part=part))

    def track_segment(self, rgb_at, count, a, mask_a, b, mask_b, cancel=None, emit=None, pace=None,
                      part='track-full'):
        def check():
            if cancel is not None and cancel():
                raise TrackCancelled()
        def finish(t, mask, confidence):
            if emit is not None:
                emit(t, mask, confidence)
            if pace is not None:
                pace()
            check()
        check()
        if a is None and b is None:
            return
        if a is None or b is None:
            key, mask, stop, step = (b, mask_b, -1, -1) if a is None else (a, mask_a, count, 1)
            if not len(range(key+step, stop, step)):
                return
            for t, m, c in self._walk(rgb_at, key, mask, stop, step, check, part):
                finish(t, m, c)
            return
        if b-a <= 1:
            return
        shape = mask_a.shape
        empty = np.zeros(shape, bool)
        forward = {}
        for t, m, c in self._walk(rgb_at, a, mask_a, b, 1, check, part):
            forward[t] = np.packbits(m.ravel()), c
            if pace is not None:
                pace()
            check()
        for t, back, cb in self._walk(rgb_at, b, mask_b, a, -1, check, part):
            packed, cf = forward.pop(t)
            front = np.unpackbits(packed, count=empty.size).reshape(shape).astype(bool)
            result, confidence = combine(front, cf, back, cb, t, a, b, empty)
            finish(t, result, confidence)
