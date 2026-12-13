"""VT3 spike harness: SAM 2.1-tiny video ONNX graphs under ONNX Runtime against VT2's optical flow.

Measures Smart select (clicks on DAVIS 2017 ground truth) and Smart track (propagation from the first
frame's mask, one key and two keys) for one model folder, as planning/video-trace.md ("VT3 spike")
reports. Needs ONNX Runtime and the model files (a folder holding constants.json and the .onnx
graphs, e.g. the installed pack's `select` or `track` part, or a spike download). DAVIS sequences:

    python tools/ai_spike.py --fetch-davis DIR blackswan car-shadow judo libby dogs-jump bmx-trees
    python tools/ai_spike.py --model .user/ai-models/sam2.1-tiny-v1/track --davis DIR --provider cpu --flow --out r.json

The select part has no memory graphs, so run it with --no-track.
"""
import _path  # noqa: F401

import argparse, glob, io, json, os, sys, threading, time, urllib.request, zipfile

URL = 'https://data.vision.ee.ethz.ch/csergi/share/davis/DAVIS-2017-trainval-480p.zip'
class HttpFile(io.RawIOBase):
    def __init__(self, url):
        self.url, self.pos = url, 0
        r = urllib.request.urlopen(urllib.request.Request(url, method='HEAD'))
        self.size = int(r.headers['Content-Length']); self.got = 0
    def seekable(self): return True
    def readable(self): return True
    def tell(self): return self.pos
    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos
    def read(self, n=-1):
        if n is None or n < 0: n = self.size - self.pos
        if n == 0 or self.pos >= self.size: return b''
        end = min(self.size, self.pos + n) - 1
        req = urllib.request.Request(self.url, headers={'Range': f'bytes={self.pos}-{end}'})
        data = urllib.request.urlopen(req).read()
        self.pos += len(data); self.got += len(data)
        return data
    def readinto(self, b):
        d = self.read(len(b)); b[:len(d)] = d; return len(d)


def fetch_davis(out, seqs):
    """Only the named sequences' frames and annotations, by HTTP range requests on the official zip."""
    f = HttpFile(URL)
    z = zipfile.ZipFile(io.BufferedReader(f, 1 << 20))
    names = [n for n in z.namelist() if any(f'/480p/{s}/' in n for s in seqs)
             and ('JPEGImages' in n or 'Annotations' in n) and not n.endswith('/')]
    for n in names:
        z.extract(n, out)
    print(len(names), 'files,', round(f.got / 1e6, 1), 'MB downloaded')


ap = argparse.ArgumentParser()
ap.add_argument('--ort', help='folder to put first on sys.path (an isolated onnxruntime install)'); ap.add_argument('--model'); ap.add_argument('--davis'); ap.add_argument('--repo')
ap.add_argument('--provider', default='cpu', choices=('cpu', 'dml', 'coreml')); ap.add_argument('--threads', type=int, default=8)
ap.add_argument('--seqs', default='blackswan,car-shadow,judo,libby,dogs-jump,bmx-trees')
ap.add_argument('--no-track', action='store_true'); ap.add_argument('--no-select', action='store_true')
ap.add_argument('--flow', action='store_true'); ap.add_argument('--max-frames', type=int, default=0)
ap.add_argument('--out'); ap.add_argument('--spin', action='store_true'); ap.add_argument('--work', type=int, default=360)
ap.add_argument('--fetch-davis', nargs='+', metavar=('DIR', 'SEQ'))
args = ap.parse_args()
if args.fetch_davis:
    fetch_davis(args.fetch_davis[0], args.fetch_davis[1:]); sys.exit(0)
if args.ort: sys.path.insert(0, args.ort)
args.repo = args.repo or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import cv2
import psutil
import onnxruntime as ort
ort.set_default_logger_severity(3)

proc = psutil.Process()
peak = [proc.memory_info().rss]
def sampler():
    while True:
        peak[0] = max(peak[0], proc.memory_info().rss); time.sleep(0.02)
threading.Thread(target=sampler, daemon=True).start()
MB = lambda b: round(b / 2**20, 1)


class Sam2:
    def __init__(self, folder, provider, threads):
        self.c = json.load(open(os.path.join(folder, 'constants.json')))
        self.size = self.c['image_size']
        self.mean = np.array(self.c['image_mean'], np.float32).reshape(1, 3, 1, 1)
        self.std = np.array(self.c['image_std'], np.float32).reshape(1, 3, 1, 1)
        self.tpe = np.array(self.c['memory_temporal_positional_encoding'], np.float32)  # [7, 64]
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.add_session_config_entry('session.intra_op.allow_spinning', '0' if not args.spin else '1')
        # ONNX Runtime 1.2x+ fuses weight-only int8 MatMuls and by default computes them with int8 activations.
        so.add_session_config_entry('session.qdq_matmulnbits_accuracy_level', '1')
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        providers = ['CPUExecutionProvider']
        if provider == 'coreml':
            providers = ['CoreMLExecutionProvider', 'CPUExecutionProvider']
        if provider == 'dml':
            so.enable_mem_pattern = False
            so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            providers = ['DmlExecutionProvider', 'CPUExecutionProvider']
        rss0 = proc.memory_info().rss
        t0 = time.perf_counter()
        self.s = {}
        for name in ('vision_encoder', 'mask_decoder', 'memory_encoder', 'memory_attention', 'pointer_tpos'):
            found = glob.glob(os.path.join(folder, '**', name + '.onnx'), recursive=True)
            if found:  # The installed pack's select part has only the encoder and decoder.
                self.s[name] = ort.InferenceSession(found[0], so, providers=providers)
        self.load_s = time.perf_counter() - t0
        self.load_rss = proc.memory_info().rss - rss0
        self.F = self.c.get('feat_size', self.size // 16)
        self.slots = ((self.s['memory_attention'].get_inputs()[2].shape[0] - 64) // (self.F * self.F)
                      if 'memory_attention' in self.s else 0)
        self.timing = {}

    def _t(self, key, fn):
        t0 = time.perf_counter(); r = fn(); self.timing.setdefault(key, []).append(time.perf_counter() - t0); return r

    def encode(self, rgb):
        img = cv2.resize(rgb, (self.size, self.size), interpolation=cv2.INTER_LINEAR).astype(np.float32) / 255.
        x = (img.transpose(2, 0, 1)[None] - self.mean) / self.std
        out = self._t('encoder', lambda: self.s['vision_encoder'].run(None, {'pixel_values': x.astype(np.float32)}))
        return dict(zip(['feats0', 'feats1', 'feats2', 'feats2_no_mem', 'pos'], out))

    def decode(self, f, cond, points, labels):
        pts = np.asarray(points, np.float32).reshape(1, 1, -1, 2)
        lab = np.asarray(labels, np.int32).reshape(1, 1, -1)
        out = self._t('decoder', lambda: self.s['mask_decoder'].run(None, dict(
            feats0=f['feats0'], feats1=f['feats1'], feats2_cond=cond, input_points=pts, input_labels=lab)))
        return dict(zip(['low', 'high', 'iou', 'score', 'ptr'], out))

    def memory(self, f, high, score, binarize):
        out = self._t('mem_encoder', lambda: self.s['memory_encoder'].run(None, dict(
            feats2=f['feats2'], high_res_mask=high.astype(np.float32),
            object_score_logits=np.asarray(score, np.float32).reshape(1, 1), binarize=np.array(binarize, np.float32))))
        return out  # tokens [F2,1,64], pos [F2,1,64]

    def attend(self, f, memory, memory_pos):
        F2 = self.F * self.F
        cur = f['feats2'].reshape(1, 256, F2).transpose(2, 0, 1).copy()
        pos = f['pos'].reshape(1, 256, F2).transpose(2, 0, 1).copy()
        return self._t('attention', lambda: self.s['memory_attention'].run(None, dict(
            current_vision_features=cur, current_vision_position_embeddings=pos,
            memory=memory.astype(np.float32), memory_pos=memory_pos.astype(np.float32)))[0])

    def ptr_pos(self, diffs):
        n = self.s['pointer_tpos'].get_inputs()[0].shape[0]
        return self._t('ptr_pos', lambda: self.s['pointer_tpos'].run(None, {'normalized_diffs': np.asarray(diffs, np.float32)})[0])

    def to_input(self, x, y, w, h):
        return [x * self.size / w, y * self.size / h]


def interior_point(mask):
    d = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5)
    y, x = np.unravel_index(np.argmax(d), d.shape)
    return x, y


def iou(a, b):
    u = np.logical_or(a, b).sum()
    return 1.0 if u == 0 else float(np.logical_and(a, b).sum() / u)


def mask_from_high(high, w, h):
    return cv2.resize(high[0, 0], (w, h), interpolation=cv2.INTER_LINEAR) > 0


def load_seq(davis, seq, maxf):
    frames = sorted(glob.glob(os.path.join(davis, 'DAVIS', 'JPEGImages', '480p', seq, '*.jpg')))
    annos = sorted(glob.glob(os.path.join(davis, 'DAVIS', 'Annotations', '480p', seq, '*.png')))
    if maxf: frames, annos = frames[:maxf], annos[:maxf]
    rgb = [cv2.cvtColor(cv2.imread(p), cv2.COLOR_BGR2RGB) for p in frames]
    from PIL import Image
    gt = [np.array(Image.open(p)) == 1 for p in annos]  # palette PNG, object id 1
    h, w = gt[0].shape
    k = args.work / max(h, w)
    size = (round(w * k), round(h * k))
    rgb = [cv2.resize(f, size, interpolation=cv2.INTER_AREA) for f in rgb]
    gt = [cv2.resize(g.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST).astype(bool) for g in gt]
    return rgb, gt


def smart_select(m, rgb, gt, idxs):
    h, w = gt[0].shape
    rows = []
    for i in idxs:
        if not gt[i].any(): continue
        t0 = time.perf_counter(); f = m.encode(rgb[i]); enc = time.perf_counter() - t0
        pts, labs, ious, dec = [], [], [], []
        x, y = interior_point(gt[i]); pts.append(m.to_input(x, y, w, h)); labs.append(1)
        for click in range(3):
            t0 = time.perf_counter(); o = m.decode(f, f['feats2_no_mem'], pts, labs); dec.append(time.perf_counter() - t0)
            pred = mask_from_high(o['high'], w, h); ious.append(iou(pred, gt[i]))
            err = np.logical_xor(pred, gt[i])
            if click == 2 or not err.any(): break
            n, lab, stats, _ = cv2.connectedComponentsWithStats(err.astype(np.uint8))
            k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            x, y = interior_point(lab == k)
            pts.append(m.to_input(x, y, w, h)); labs.append(1 if gt[i][y, x] else 0)
        rows.append(dict(frame=i, encoder_s=enc, decoder_s=dec, iou=ious))
    return rows


def key_from_mask(m, f, mask, w, h):
    """Conditioning memory and object pointer from a painted (non-point) key mask."""
    big = cv2.resize(mask.astype(np.uint8), (m.size, m.size), interpolation=cv2.INTER_NEAREST).astype(np.float32)
    logits = (big * 20. - 10.)[None, None]
    ys, xs = np.nonzero(mask)
    x, y = interior_point(mask)
    pts = [m.to_input(xs.min(), ys.min(), w, h), m.to_input(xs.max(), ys.max(), w, h), m.to_input(x, y, w, h)]
    o = m.decode(f, f['feats2_no_mem'], pts, [2, 3, 1])
    score = 10. if mask.any() else -10.
    tokens, pos = m.memory(f, logits, score, 1.)
    return dict(tokens=tokens, pos=pos, ptr=o['ptr'].reshape(256), cond=True)


def track(m, rgb, key_mask):
    """Propagation from frame 0's key mask (pass rgb reversed for a backward pass)."""
    h, w = key_mask.shape
    F2 = m.F * m.F
    mem = {}  # frame -> dict(tokens,pos,ptr,cond)
    out_masks, per_frame, scores = [key_mask], [], []
    f0 = m.encode(rgb[0])
    mem[0] = key_from_mask(m, f0, key_mask, w, h)
    n = len(rgb)
    max_ptr = min(n, 16)
    for t in range(1, n):
        t0 = time.perf_counter()
        f = m.encode(rgb[t])
        cond = [k for k in mem if mem[k]['cond']]
        recent_budget = m.slots - len(cond)
        recent = [t - d for d in range(1, m.slots) if t - d in mem and not mem[t - d]['cond']][:recent_budget]
        blocks, poss = [], []
        for k in cond:
            blocks.append(mem[k]['tokens']); poss.append(mem[k]['pos'] + m.tpe[m.slots - 1].reshape(1, 1, 64))
        for k in recent:
            d = t - k
            blocks.append(mem[k]['tokens']); poss.append(mem[k]['pos'] + m.tpe[d - 1].reshape(1, 1, 64))
        while len(blocks) < m.slots:  # pad by duplicating the most recent block
            blocks.append(blocks[-1]); poss.append(poss[-1])
        # object pointers: conditioning frames, then the last frames, up to 16
        ptrs = [(t - k, mem[k]['ptr']) for k in cond if t - k < 16 or True][:16]
        for d in range(1, max_ptr):
            if len(ptrs) >= 16: break
            k = t - d
            if k in mem and not mem[k]['cond']: ptrs.append((d, mem[k]['ptr']))
        diffs = np.array([p[0] for p in ptrs], np.float32) / max(1, max_ptr - 1)
        vec = np.stack([p[1] for p in ptrs])  # [P,256]
        ppos = m.ptr_pos(np.concatenate([diffs, np.repeat(diffs[-1:], 16 - len(diffs))]))[:len(diffs)]
        while len(vec) < 16:
            vec = np.concatenate([vec, vec[-1:]]); ppos = np.concatenate([ppos, ppos[-1:]])
        ptr_tokens = vec.reshape(16, 4, 64).reshape(64, 1, 64)
        ptr_pos = np.repeat(ppos, 4, axis=0).reshape(64, 1, 64)
        memory = np.concatenate(blocks + [ptr_tokens])
        memory_pos = np.concatenate(poss + [ptr_pos])
        condf = m.attend(f, memory, memory_pos)
        o = m.decode(f, condf, [[0., 0.]], [-1])
        tokens, pos = m.memory(f, o['high'], o['score'].reshape(1, 1), 0.)
        mem[t] = dict(tokens=tokens, pos=pos, ptr=o['ptr'].reshape(256), cond=False)
        for k in [k for k in mem if not mem[k]['cond'] and k < t - 16]:
            del mem[k]
        out_masks.append(mask_from_high(o['high'], w, h))
        scores.append(float(o['score'].ravel()[0]))
        per_frame.append(time.perf_counter() - t0)
    return out_masks, per_frame, scores


def blend(front, back, t, a, b):
    sys.path.insert(0, args.repo)
    from phosphor.engine.trace_track import sdf
    df, db = (b - t) / (b - a), (t - a) / (b - a)
    union = np.count_nonzero(front | back)
    j = np.count_nonzero(front & back) / union if union else 1.
    return (df * sdf(front) + db * sdf(back)) / (df + db) < 0 if j >= .5 else (front if df >= db else back)


def flicker(masks):
    return float(np.mean([1 - iou(a, b) for a, b in zip(masks, masks[1:])]))


def flow_track(repo, rgb, key_mask, last_mask=None):
    sys.path.insert(0, repo)
    from phosphor.engine import trace_track
    gray = [cv2.cvtColor(f, cv2.COLOR_RGB2GRAY) for f in rgb]
    flows = trace_track.FlowCache()
    res = {0: key_mask}
    t0 = time.perf_counter()
    n = len(gray)
    trace_track.track_segment(lambda i: gray[i], n, 0, key_mask, None if last_mask is None else n - 1, last_mask, flows,
                              emit=lambda i, m, c: res.__setitem__(i, m))
    dt = time.perf_counter() - t0
    if last_mask is not None: res[n - 1] = last_mask
    return [res[i] for i in range(len(gray))], dt / max(1, len(gray) - 1)


result = dict(args=vars(args), sequences={})
m = None
if not (args.no_track and args.no_select):
    m = Sam2(args.model, args.provider, args.threads)
    result.update(load_s=m.load_s, load_rss_mb=MB(m.load_rss), slots=m.slots, size=m.size)
    print('loaded', round(m.load_s, 2), 's', MB(m.load_rss), 'MB', 'slots', m.slots, flush=True)
for seq in args.seqs.split(','):
    rgb, gt = load_seq(args.davis, seq, args.max_frames)
    r = dict(frames=len(rgb), size=list(gt[0].shape))
    if m and not args.no_select:
        r['select'] = smart_select(m, rgb, gt, sorted({0, len(rgb) // 2, len(rgb) - 1}))
    if m and not args.no_track:
        if len(m.timing.get('encoder', [])) > 0:
            m.timing = {}
        masks, per, scores = track(m, rgb, gt[0])
        r['track_iou'] = [iou(a, b) for a, b in zip(masks[1:], gt[1:])]
        r['track_mean_iou'] = float(np.mean(r['track_iou']))
        r['track_ms_per_frame'] = 1000 * float(np.median(per))
        r['track_parts_ms'] = {k: 1000 * float(np.median(v)) for k, v in m.timing.items()}
        r['track_min_score'] = min(scores)
        r['track_flicker'] = flicker(masks); r['gt_flicker'] = flicker(gt)
        back, _, _ = track(m, rgb[::-1], gt[-1]); back = back[::-1]
        n = len(rgb)
        two = [gt[0]] + [blend(masks[t], back[t], t, 0, n - 1) for t in range(1, n - 1)] + [gt[-1]]
        r['track2_mean_iou'] = float(np.mean([iou(a, b) for a, b in zip(two[1:-1], gt[1:-1])]))
        r['track2_flicker'] = flicker(two)
    if args.flow:
        fm, per = flow_track(args.repo, rgb, gt[0])
        r['flow_iou'] = [iou(a, b) for a, b in zip(fm[1:], gt[1:])]
        r['flow_mean_iou'] = float(np.mean(r['flow_iou']))
        r['flow_ms_per_frame'] = 1000 * per
        r['flow_flicker'] = flicker(fm); r['gt_flicker'] = flicker(gt)
        f2, _ = flow_track(args.repo, rgb, gt[0], gt[-1])
        r['flow2_mean_iou'] = float(np.mean([iou(a, b) for a, b in zip(f2[1:-1], gt[1:-1])]))
        r['flow2_flicker'] = flicker(f2)
    result['sequences'][seq] = r
    print(seq, {k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items() if not isinstance(v, (list, dict))},
          'sel', [[round(x, 3) for x in s['iou']] for s in r.get('select', [])], flush=True)
result['peak_rss_mb'] = MB(peak[0])
json.dump(result, open(args.out, 'w'), indent=1)
print('peak rss', MB(peak[0]), 'MB')
