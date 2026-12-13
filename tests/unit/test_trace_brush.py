"""Synthetic colour selections and deterministic refinement."""
import unittest
from unittest import mock

import cv2
import numpy as np

from phosphor.engine.trace_brush import lab_image, edge_map, stamp, snap_stamp, magic_wand, grabcut_refine, _morph


def iou(a, b):
    return np.count_nonzero(a & b)/np.count_nonzero(a | b)


class TraceBrushTest(unittest.TestCase):
    def test_grabcut_accepts_background_inside_dilation(self):
        for shape, area, band in (((202, 360), np.s_[5:197, 5:355], 7),
                                  ((100, 100), np.s_[10:30, 10:30], 0)):
            with self.subTest(band=band):
                mask = np.zeros(shape, bool)
                mask[area] = True
                rgb = np.zeros((*shape, 3), np.uint8)
                rgb[mask] = 255
                # Inspect the initialization, then run the real algorithm as well.
                def inspect(image, labels, *args):
                    self.assertTrue(np.any((labels == cv2.GC_BGD) | (labels == cv2.GC_PR_BGD)))
                    self.assertTrue(np.any(labels == cv2.GC_PR_FGD))
                    if band == 7:
                        self.assertTrue(np.any(labels == cv2.GC_PR_BGD))
                with mock.patch('phosphor.engine.trace_brush.cv2.grabCut', side_effect=inspect):
                    grabcut_refine(mask, rgb, band=band)
                np.testing.assert_array_equal(grabcut_refine(mask, rgb, band=band), mask)

    def test_erosion_preserves_foreground_at_frame_edges(self):
        mask = np.zeros((202, 360), bool)
        mask[40:140, :12] = True
        eroded = _morph(mask, 7, erode=True)
        self.assertTrue(eroded[60:120, :5].all())
        self.assertFalse(eroded[:, 5:].any())
        full = np.ones((20, 20), bool)
        self.assertTrue(_morph(full, 7, erode=True).all())
        np.testing.assert_array_equal(_morph(mask, 7), cv2.dilate(
            mask.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)),
            borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool))

    def test_colour_boundary_keeps_clicked_pixel(self):
        for tolerance in (0, 10):
            wand = magic_wand(self.empty, self.lab, self.edges, (105, 30), tolerance)
            snap = snap_stamp(self.empty, self.lab, self.edges, [(105, 30)], 5, tolerance)
            for result in (wand, snap):
                self.assertTrue(result[30, 105])
                self.assertFalse(result[:, :105].any())

    def setUp(self):
        y, x = np.ogrid[:128, :160]
        self.disc = (x-45)**2+(y-60)**2 <= 40**2
        self.rgb = np.empty((128, 160, 3), np.uint8)
        self.rgb[:] = (0, 0, 255)
        self.rgb[self.disc] = (255, 0, 0)
        self.rgb[20:45, 105:130] = (0, 255, 0)
        self.lab = lab_image(self.rgb)
        self.edges = edge_map(self.rgb)
        self.empty = np.zeros(self.disc.shape, bool)

    def test_colour_and_edges(self):
        self.assertEqual(self.lab.dtype, np.float32)
        self.assertEqual(self.edges.dtype, bool)
        np.testing.assert_array_equal(self.lab, lab_image(self.rgb))
        np.testing.assert_array_equal(self.edges, edge_map(self.rgb))

    def test_wand(self):
        result = magic_wand(self.empty, self.lab, self.edges, (45., 60.), 10)
        self.assertGreater(iou(result, self.disc), .97)
        flat = magic_wand(self.empty, self.lab, self.edges, (45, 60), 0, edge_stop=False)
        np.testing.assert_array_equal(flat, self.disc)
        green = magic_wand(self.empty, self.lab, self.edges, (115, 30), 0, edge_stop=False)
        self.assertEqual(green.sum(), 25*25)
        removed = magic_wand(self.disc, self.lab, self.edges, (45, 60), 0, add=False, edge_stop=False)
        self.assertFalse(removed.any())

    def test_edge_stop_and_seed_exception(self):
        rgb = np.full((64, 80, 3), 220, np.uint8)
        rgb[:, 40] = 0
        lab, edges = lab_image(rgb), edge_map(rgb)
        empty = np.zeros((64, 80), bool)
        stopped = magic_wand(empty, lab, edges, (10, 30), 150)
        crossed = magic_wand(empty, lab, edges, (10, 30), 150, edge_stop=False)
        self.assertFalse(stopped[:, 50:].any())
        self.assertTrue(crossed[:, 50:].all())
        edges = np.zeros_like(self.empty)
        edges[60, 45] = True
        self.assertTrue(magic_wand(self.empty, self.lab, edges, (45, 60), 0)[60, 45])
        self.assertTrue(snap_stamp(self.empty, self.lab, edges, [(45, 60)], 5, 0)[60, 45])

    def test_stamps(self):
        points = [(70., 60.), (80., 60.)]
        plain = stamp(self.empty, points, 15)
        snapped = snap_stamp(self.empty, self.lab, self.edges, points, 15, 10)
        self.assertTrue((plain & ~self.disc).any())
        self.assertFalse((snapped & ~self.disc).any())
        self.assertTrue(snapped.any())
        self.assertFalse(stamp(plain, points, 15, add=False).any())
        self.assertFalse(snap_stamp(snapped, self.lab, self.edges, points, 15, 10, add=False).any())
        connected = stamp(self.empty, [(10, 10), (100, 10)], 2)
        self.assertTrue(connected[10, 10:101].all())

    def test_grabcut(self):
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
        rough = cv2.dilate(self.disc.astype(np.uint8), kernel).astype(bool)
        result = grabcut_refine(rough, self.rgb, band=8)
        self.assertGreater(iou(result, self.disc), .95)
        self.assertGreater(iou(result, self.disc), iou(rough, self.disc))
        np.testing.assert_array_equal(result, grabcut_refine(rough, self.rgb, band=8))
        for mask, message in ((self.empty, 'Paint a rough mask first.'), (~self.empty, 'Leave some background')):
            with self.assertRaisesRegex(ValueError, message): grabcut_refine(mask, self.rgb)
        thin = np.zeros_like(self.empty)
        thin[60, 35:55] = True
        self.assertEqual(grabcut_refine(thin, self.rgb, band=8).dtype, bool)

    def test_inputs_unchanged(self):
        snapshots = [v.copy() for v in (self.disc, self.rgb, self.lab, self.edges)]
        stamp(self.disc, [(30, 30)], 10)
        snap_stamp(self.disc, self.lab, self.edges, [(45, 60)], 15, 20)
        magic_wand(self.disc, self.lab, self.edges, (45, 60), 10)
        grabcut_refine(self.disc, self.rgb)
        for before, after in zip(snapshots, (self.disc, self.rgb, self.lab, self.edges)):
            np.testing.assert_array_equal(before, after)
