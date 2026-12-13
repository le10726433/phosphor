"""Deterministic, Qt-free mask painting and colour selection."""
import threading

import cv2
import numpy as np

_GRABCUT_LOCK = threading.Lock()


def lab_image(rgb):
    """RGB bytes to floating-point Lab."""
    return cv2.cvtColor(rgb.astype(np.float32)/255, cv2.COLOR_RGB2Lab)


def edge_map(rgb):
    """Canny barriers from a lightly blurred grayscale image."""
    gray = cv2.GaussianBlur(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (3, 3), 0)
    median = float(np.median(gray))
    lower = max(10, .66*median)
    upper = max(lower+10, min(255, 1.33*median))
    return cv2.Canny(gray, lower, upper).astype(bool)


def _point(point):
    return tuple(int(round(v)) for v in point)


def _combine(mask, painted, add):
    mask = np.asarray(mask, dtype=bool)
    return mask | painted if add else mask & ~painted


def stamp(mask, points, radius, add=True):
    """Paint connected round stamps along a path."""
    painted = np.zeros(mask.shape, dtype=np.uint8)
    radius = max(0, int(round(radius)))
    points = [_point(point) for point in points]
    for i, point in enumerate(points):
        cv2.circle(painted, point, radius, 1, -1, cv2.LINE_8)
        if i:
            cv2.line(painted, points[i-1], point, 1, 2*radius+1, cv2.LINE_8)
    return _combine(mask, painted.astype(bool), add)


def _component(candidate, x, y):
    if not candidate[y, x]:
        return np.zeros(candidate.shape, dtype=bool)
    _, labels = cv2.connectedComponents(candidate.astype(np.uint8), connectivity=4)
    return labels == labels[y, x]


def _ignore_seed_edges(edges, x, y):
    result = np.array(edges, dtype=bool, copy=True)
    result[max(0, y-1):y+2, max(0, x-1):x+2] = False
    return result


def magic_wand(mask, lab, edges, seed, tolerance, add=True, edge_stop=True):
    """Select the seed's connected colour region."""
    x, y = _point(seed)
    h, w = mask.shape
    if not (0 <= x < w and 0 <= y < h):
        return np.array(mask, dtype=bool, copy=True)
    reference = lab[max(0, y-1):y+2, max(0, x-1):x+2].mean(axis=(0, 1))
    if np.linalg.norm(lab[y, x]-reference) > tolerance:
        reference = lab[y, x]
    candidate = np.linalg.norm(lab-reference, axis=2) <= tolerance
    if edge_stop:
        candidate &= ~_ignore_seed_edges(edges, x, y)
    return _combine(mask, _component(candidate, x, y), add)


def snap_stamp(mask, lab, edges, points, radius, tolerance, add=True):
    """Paint locally connected colour regions within round stamps."""
    painted = np.zeros(mask.shape, dtype=bool)
    h, w = mask.shape
    radius = max(0, int(round(radius)))
    centres = []
    previous = None
    for point in points:
        point = np.asarray(point, dtype=float)
        if previous is not None:
            steps = max(1, int(np.ceil(np.linalg.norm(point-previous)/max(1, radius/2))))
            centres.extend(previous+(point-previous)*i/steps for i in range(1, steps))
        centres.append(point)
        previous = point
    for centre in centres:
        x, y = _point(centre)
        if not (0 <= x < w and 0 <= y < h): continue
        left, top = max(0, x-radius), max(0, y-radius)
        right, bottom = min(w, x+radius+1), min(h, y+radius+1)
        rows, cols = np.ogrid[top:bottom, left:right]
        candidate = ((cols-x)**2+(rows-y)**2 <= radius**2)
        candidate &= np.linalg.norm(lab[top:bottom, left:right]-lab[y, x], axis=2) <= tolerance
        barriers = _ignore_seed_edges(edges[top:bottom, left:right], x-left, y-top)
        candidate &= ~barriers
        painted[top:bottom, left:right] |= _component(candidate, x-left, y-top)
    return _combine(mask, painted, add)


def _morph(mask, band, erode=False):
    if band == 0: return mask.copy()
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*band+1, 2*band+1))
    operation = cv2.erode if erode else cv2.dilate
    border = cv2.BORDER_REPLICATE if erode else cv2.BORDER_CONSTANT
    return operation(mask.astype(np.uint8), kernel, borderType=border, borderValue=0).astype(bool)


def grabcut_refine(mask, rgb, iterations=3, band=None):
    """Refine a rough foreground with reproducible GrabCut."""
    mask = np.asarray(mask, dtype=bool)
    if not mask.any(): raise ValueError('Paint a rough mask first.')
    if mask.all(): raise ValueError('Leave some background outside the mask.')
    h, w = mask.shape
    band = max(2, round(.02*max(h, w))) if band is None else max(0, int(round(band)))
    rows, cols = np.nonzero(mask)
    padding = 2*band + 2
    top, bottom = max(0, rows.min()-padding), min(h, rows.max()+padding+1)
    left, right = max(0, cols.min()-padding), min(w, cols.max()+padding+1)
    box = np.s_[top:bottom, left:right]
    if mask[box].all():
        box = np.s_[:h, :w]
    foreground = _morph(mask, band, True)
    while band > 0 and not foreground.any():
        band //= 2
        foreground = _morph(mask, band, True)
    dilated = _morph(mask, band)[box]
    gc = np.full(mask[box].shape, cv2.GC_PR_BGD, dtype=np.uint8)
    gc[mask[box]] = cv2.GC_PR_FGD
    gc[~dilated] = cv2.GC_BGD
    if band > 0: gc[foreground[box]] = cv2.GC_FGD
    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    bgr = cv2.cvtColor(rgb[box], cv2.COLOR_RGB2BGR)
    with _GRABCUT_LOCK:
        cv2.setRNGSeed(0)
        cv2.grabCut(bgr, gc, None, bgd, fgd, iterations, cv2.GC_INIT_WITH_MASK)
    result = mask.copy()
    result[box] = (gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)
    return result
