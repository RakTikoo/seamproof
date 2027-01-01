"""Tests for seamproof.  All fixtures are synthetic and generated here."""
import io
import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr
from pathlib import Path

import numpy as np
from PIL import Image

from seamproof import cli, core

rng = np.random.default_rng(7)
H = W = 128
YY, XX = np.mgrid[0:H, 0:W]


def vignette_texture() -> np.ndarray:
    base = core.toroidal_gaussian(rng.normal(128, 40, (H, W, 3)), 6.0)
    ramp = (XX[..., None] / W) * 90.0
    bowl = (((XX - W / 2) ** 2 + (YY - H / 2) ** 2) / (W**2) * 60.0)[..., None]
    return np.clip(base + ramp - bowl, 0, 255)


def blob_height() -> np.ndarray:
    hh = np.zeros((H, W))
    r = np.random.default_rng(3)
    for _ in range(14):
        cy, cx = r.integers(0, H), r.integers(0, W)
        amp, rad = r.uniform(60, 160), r.uniform(8, 20)
        hh += amp * np.exp(-((YY - cy) ** 2 + (XX - cx) ** 2) / (2 * rad**2))
    return np.clip(hh, 0, 255)


def save_png(path: Path, arr: np.ndarray) -> None:
    a = np.clip(np.rint(arr), 0, 255).astype(np.uint8)
    if a.ndim == 2:
        Image.fromarray(a, "L").save(path)
    elif a.ndim == 3 and a.shape[2] == 1:
        Image.fromarray(a[:, :, 0], "L").save(path)
    else:
        Image.fromarray(a, "RGB").save(path)


_COLOR_TYPES = {1: 0, 2: 4, 3: 2, 4: 6}


def save_png16(path: Path, values: np.ndarray) -> None:
    """Write HxWxC uint16 samples as a 16-bit PNG (filter 0 scanlines)."""
    h, w, c = values.shape

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\x00" + values[y].astype(">u2").tobytes() for y in range(h))
    header = struct.pack(">IIBBBBB", w, h, 16, _COLOR_TYPES[c], 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def png_header(path: Path):
    """Return (width, height, bit depth, color type, interlace) from IHDR."""
    data = path.read_bytes()
    assert data[12:16] == b"IHDR"
    width, height, depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", data[16:29])
    return width, height, depth, color_type, interlace


class TestScoreAndFix(unittest.TestCase):
    def setUp(self):
        self.geom = core.blend_geometry(H, W)

    def test_vignette_score_drops_by_large_factor(self):
        img = vignette_texture()
        before = core.seam_score(img)["score"]
        after = core.seam_score(core.fix_array(img, "albedo", self.geom))["score"]
        self.assertGreater(before, 20.0)
        self.assertLess(after, before / 8.0)

    def test_mismatched_halves_score_drops(self):
        img = np.clip(90 + (XX[..., None] >= W // 2) * 90 + rng.normal(0, 18, (H, W, 3)), 0, 255)
        before = core.seam_score(img)["score"]
        after = core.seam_score(core.fix_array(img, "single", self.geom))["score"]
        self.assertGreater(before, 20.0)
        self.assertLess(after, before / 8.0)

    def test_tiled_rescore_agrees_with_score(self):
        fixed = core.fix_array(vignette_texture(), "albedo", self.geom)
        self.assertAlmostEqual(core.seam_score(fixed)["score"], core.tiled_score(fixed), delta=1.0)

    def test_interior_bit_identical_without_detrend(self):
        tex = np.clip(core.toroidal_gaussian(rng.normal(128, 50, (H, W, 3)), 3.0), 0, 255)
        fixed = core.fix_array(tex, "albedo", self.geom, use_detrend=False)
        b = self.geom["band"]
        interior = np.s_[b + 1 : H - b - 1, b + 1 : W - b - 1]
        self.assertTrue(np.array_equal(fixed[interior], tex[interior]))

    def test_normal_map_unit_length_after_fix(self):
        nrm = core.normal_from_height(blob_height()[:, :, None], strength=2.0)
        fixed = core.fix_array(nrm, "normal", self.geom)
        v = fixed / 127.5 - 1.0
        norms = np.linalg.norm(v, axis=2)
        self.assertTrue(np.allclose(norms, 1.0, atol=0.01))

    def test_honesty_unique_object_crossing_edge(self):
        # Giant white disk on the left edge, giant black disk on the right,
        # white bar over the top, black bar under the bottom: no blend can
        # honestly fix this, and the report must not claim success.
        img = np.full((H, W, 3), 105.0) + rng.normal(0, 3, (H, W, 3))
        img[(YY - 64) ** 2 + XX**2 < 42**2] = 252.0
        img[(YY - 64) ** 2 + (XX - (W - 1)) ** 2 < 42**2] = 5.0
        img[:10, :] = 240.0
        img[-10:, :] = 20.0
        before = core.seam_score(img)["score"]
        fixed = core.fix_array(img, "single", self.geom)
        after = core.seam_score(fixed)["score"]
        repaint = core.band_delta(img, self.geom)
        self.assertGreater(before, 100.0)
        self.assertGreater(repaint, 25.0)
        self.assertTrue(core.verdict(after, repaint).startswith("poor"))


class TestRegistration(unittest.TestCase):
    def test_set_stays_registered_after_shared_fix(self):
        height = blob_height()
        normal = core.normal_from_height(height[:, :, None], strength=2.0)
        rough = np.clip(255.0 - height, 0, 255)[:, :, None]
        geom = core.blend_geometry(H, W)
        fixed_h = core.fix_array(height[:, :, None], "height", geom)
        fixed_n = core.fix_array(normal, "normal", geom)
        fixed_r = core.fix_array(rough, "roughness", geom)

        # Same geometry => the set of changed pixels is identical for the
        # two data maps that get no extra per-map step.
        changed_h = np.abs(fixed_h[:, :, 0] - height) > 0
        changed_r = np.abs(fixed_r[:, :, 0] - (255.0 - height)) > 0
        self.assertTrue(np.array_equal(changed_h, changed_r))

        # Recompute the normal from the fixed height; it must still agree
        # with the fixed normal map.
        recomputed = core.normal_from_height(fixed_h, strength=2.0)

        def unit(rgb):
            v = rgb / 127.5 - 1.0
            return v / np.linalg.norm(v, axis=2, keepdims=True)

        cosang = np.clip(np.sum(unit(recomputed) * unit(fixed_n), axis=2), -1, 1)
        ang = np.degrees(np.arccos(cosang))
        self.assertLess(float(ang.mean()), 3.0)
        self.assertLess(float(np.percentile(ang, 95)), 10.0)


class TestFlipNormalY(unittest.TestCase):
    """--flip-normal-y: DirectX (Y-) normal maps (issue #1)."""

    def setUp(self):
        self.geom = core.blend_geometry(H, W)
        self.normal = core.normal_from_height(blob_height()[:, :, None], strength=2.0)

    @staticmethod
    def _dx(arr: np.ndarray) -> np.ndarray:
        """The DirectX (Y-) version of a normal map: green inverted."""
        out = arr.copy()
        out[:, :, 1] = 255.0 - out[:, :, 1]
        return out

    def test_dx_map_with_flag_matches_gl_map_without(self):
        # The issue's worked example, at core level: fixing the DX map
        # with the flag must give (within rounding) the green-inversion
        # of fixing the GL map with no flag.
        gl_fixed = core.fix_array(self.normal, "normal", self.geom)
        dx_fixed = core.fix_array(self._dx(self.normal), "normal", self.geom, flip_normal_y=True)
        self.assertTrue(np.allclose(dx_fixed, self._dx(gl_fixed), atol=1e-6))
        self.assertTrue(np.allclose(self._dx(dx_fixed), gl_fixed, atol=1e-6))

    def test_flag_leaves_other_map_types_unchanged(self):
        height = blob_height()[:, :, None]
        albedo = np.clip(np.concatenate([height] * 3, axis=2), 0, 255)
        for arr, mtype in ((albedo, "albedo"), (height, "height"), (height, "roughness")):
            plain = core.fix_array(arr, mtype, self.geom)
            flagged = core.fix_array(arr, mtype, self.geom, flip_normal_y=True)
            self.assertTrue(np.array_equal(plain, flagged), mtype)

    def test_flag_preserves_dx_result_and_stays_unit_length(self):
        # Every step of the pipeline (blend weights, re-normalisation)
        # commutes with green inversion - REVIEW.md section 8 measured
        # the deviation at ~1e-13 - so a DX map was already blended in
        # its own convention.  The flag's flip-in / flip-out must
        # therefore reproduce the unflagged result exactly (within
        # rounding): this pins the guarantee so a future asymmetric
        # blend step cannot silently break DirectX sets.
        dx = self._dx(self.normal)
        plain = core.fix_array(dx, "normal", self.geom)
        flagged = core.fix_array(dx, "normal", self.geom, flip_normal_y=True)
        self.assertTrue(np.allclose(plain, flagged, atol=1e-6))
        v = flagged / 127.5 - 1.0
        norms = np.linalg.norm(v, axis=2)
        self.assertTrue(np.allclose(norms, 1.0, atol=0.01))

    def test_dx_set_stays_registered_after_flagged_fix(self):
        height = blob_height()
        geom = core.blend_geometry(H, W)
        fixed_h = core.fix_array(height[:, :, None], "height", geom)
        fixed_dx = core.fix_array(self._dx(self.normal), "normal", geom, flip_normal_y=True)
        # The output stays Y-, so flip it back to GL before comparing
        # with the normal recomputed from the fixed height.
        fixed_n = self._dx(fixed_dx)
        recomputed = core.normal_from_height(fixed_h, strength=2.0)

        def unit(rgb):
            v = rgb / 127.5 - 1.0
            return v / np.linalg.norm(v, axis=2, keepdims=True)

        cosang = np.clip(np.sum(unit(recomputed) * unit(fixed_n), axis=2), -1, 1)
        ang = np.degrees(np.arccos(cosang))
        self.assertLess(float(ang.mean()), 3.0)
        self.assertLess(float(np.percentile(ang, 95)), 10.0)

    def test_cli_flag_flips_only_the_normal_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            height = blob_height()
            albedo = np.stack([height] * 3, axis=2)

            def write_set(folder: Path, normal: np.ndarray) -> None:
                folder.mkdir(parents=True)
                save_png(folder / "rock_albedo.png", albedo)
                save_png(folder / "rock_height.png", height)
                save_png(folder / "rock_normal.png", normal)

            gl_in, dx_in = root / "gl", root / "dx"
            write_set(gl_in, self.normal)
            write_set(dx_in, self._dx(self.normal))
            gl_out, dx_out, dx_plain_out = root / "gl_out", root / "dx_out", root / "dx_plain_out"
            quiet = lambda *_: None
            self.assertEqual(cli.process(gl_in, gl_out, log=quiet), 0)
            self.assertEqual(cli.process(dx_in, dx_out, flip_normal_y=True, log=quiet), 0)
            self.assertEqual(cli.process(dx_in, dx_plain_out, log=quiet), 0)

            def load(folder: Path, name: str) -> np.ndarray:
                with Image.open(folder / name) as img:
                    return np.asarray(img).astype(np.float64)

            # Non-normal outputs are byte-identical between the runs.
            for name in ("rock_albedo.png", "rock_height.png"):
                self.assertEqual((gl_out / name).read_bytes(), (dx_out / name).read_bytes(), name)
            # The worked example end to end: the DX set fixed with the
            # flag is the GL fix expressed in Y- (its green channel
            # inverted), within PNG rounding - the same map, kept in
            # the set's own convention.
            expected = load(gl_out, "rock_normal.png")
            expected[:, :, 1] = 255.0 - expected[:, :, 1]
            self.assertTrue(np.allclose(load(dx_out, "rock_normal.png"), expected, atol=1.0))
            # And the flag's flip-in / flip-out preserves the DX result
            # the unflagged run already produced (the section-8 symmetry).
            self.assertTrue(
                np.allclose(load(dx_out, "rock_normal.png"), load(dx_plain_out, "rock_normal.png"), atol=1.0)
            )


class TestNames(unittest.TestCase):
    def test_parse_map_name(self):
        self.assertEqual(cli.parse_map_name("rock_albedo.png"), ("rock", "albedo"))
        self.assertEqual(cli.parse_map_name("rock_basecolor.png"), ("rock", "albedo"))
        self.assertEqual(cli.parse_map_name("rock_normal.png"), ("rock", "normal"))
        self.assertEqual(cli.parse_map_name("rock_roughness.png"), ("rock", "roughness"))
        self.assertEqual(cli.parse_map_name("rock_height.png"), ("rock", "height"))
        self.assertEqual(cli.parse_map_name("photo.png"), ("photo", "single"))


class TestCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_set(self, folder: Path, size=(128, 128), skip=()):
        folder.mkdir(parents=True, exist_ok=True)
        height = blob_height()
        if size != (128, 128):
            height = np.asarray(Image.fromarray(height.astype(np.uint8)).resize(size))
        if "albedo" not in skip:
            save_png(folder / "rock_albedo.png", np.stack([height] * 3, axis=2))
        if "normal" not in skip:
            save_png(folder / "rock_normal.png", core.normal_from_height(height[:, :, None], 2.0))
        if "height" not in skip:
            save_png(folder / "rock_height.png", height)

    def test_alpha_ramp_seam_is_fixed(self):
        # A flat colour with a full 0 -> 255 horizontal alpha ramp: the
        # colour always scores 0, but the alpha wrap edge is a hard step.
        # After the fix the alpha must be continuous there (<= 2), i.e.
        # read like a fixed colour channel.
        size = 512
        src = self.root / "in"
        src.mkdir(parents=True, exist_ok=True)
        alpha = np.rint(np.tile(np.linspace(0, 255, size), (size, 1))).astype(np.uint8)
        rgb = np.zeros((size, size, 3), dtype=np.uint8)
        rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2] = 100, 150, 200
        Image.fromarray(np.dstack([rgb, alpha]), "RGBA").save(src / "ramp.png")

        out = self.root / "out"
        rc = cli.process(src, out, log=lambda *_: None)
        self.assertEqual(rc, 0)
        with Image.open(out / "ramp.png") as image:
            self.assertEqual(image.mode, "RGBA")
            fixed = np.asarray(image).astype(np.float64)

        with Image.open(src / "ramp.png") as image:
            before = core.seam_score(np.asarray(image)[:, :, 3:4].astype(np.float64))["score"]
        after = core.seam_score(fixed[:, :, 3:4])["score"]
        self.assertGreater(before, 50.0)
        self.assertLessEqual(after, 2.0)

    def test_fully_opaque_alpha_unchanged(self):
        # No transparency variation: the alpha channel must stay 255
        # everywhere, exactly as before alpha seams were fixed.
        src = self.root / "in"
        src.mkdir(parents=True, exist_ok=True)
        rgb = np.clip(vignette_texture(), 0, 255).astype(np.uint8)
        alpha = np.full((H, W), 255, dtype=np.uint8)
        Image.fromarray(np.dstack([rgb, alpha]), "RGBA").save(src / "opaque.png")

        out = self.root / "out"
        rc = cli.process(src, out, log=lambda *_: None)
        self.assertEqual(rc, 0)
        with Image.open(out / "opaque.png") as image:
            fixed = np.asarray(image)
        self.assertTrue(np.array_equal(fixed[:, :, 3], alpha))

    def test_fix_folder_set(self):
        src = self.root / "in"
        self._write_set(src)
        out = self.root / "out"
        logs: list[str] = []
        rc = cli.process(src, out, log=logs.append)
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         ["rock_albedo.png", "rock_height.png", "rock_normal.png"])
        self.assertTrue(any("shared geometry" in line for line in logs))

    def test_score_only_writes_nothing(self):
        src = self.root / "in"
        self._write_set(src)
        out = self.root / "out"
        rc = cli.main([ "fix", str(src), "--out", str(out), "--score-only"])
        self.assertEqual(rc, 0)
        self.assertFalse(out.exists() and any(out.iterdir()))

    def test_mismatched_sizes_clean_error(self):
        src = self.root / "in"
        self._write_set(src)
        save_png(src / "rock_roughness.png", np.zeros((64, 64)))  # wrong size
        with self.assertRaises(cli.UserError) as ctx:
            cli.process(src, self.root / "out", log=lambda *_: None)
        self.assertIn("size mismatch", str(ctx.exception))

    def test_missing_albedo_warns_but_succeeds(self):
        src = self.root / "in"
        self._write_set(src, skip=("albedo",))
        logs: list[str] = []
        rc = cli.process(src, self.root / "out", log=logs.append)
        self.assertEqual(rc, 0)
        self.assertTrue(any("no albedo" in line for line in logs))

    def test_one_by_one_image(self):
        src = self.root / "tiny.png"
        Image.new("RGB", (1, 1), (200, 10, 10)).save(src)
        out = self.root / "out"
        out.mkdir()
        logs: list[str] = []
        rc = cli.process(src, out, log=logs.append)
        self.assertEqual(rc, 0)
        self.assertTrue(any("too small" in line for line in logs))
        self.assertTrue((out / "tiny.png").exists())

    def test_16_bit_grayscale_png_keeps_interior_precision(self):
        src = self.root / "height16.png"
        out = self.root / "out"
        values = np.linspace(0x1234, 0xFF00, 64 * 64, dtype=np.uint16).reshape(64, 64)
        Image.fromarray(values).save(src)

        self.assertEqual(cli.main(["fix", str(src), "--out", str(out), "--band", "4"]), 0)
        with Image.open(out / src.name) as image:
            self.assertGreaterEqual(np.asarray(image).dtype.itemsize, 2)
            np.testing.assert_array_equal(np.asarray(image)[8:-8, 8:-8], values[8:-8, 8:-8])

    def test_16_bit_colour_keeps_depth_and_improves_seam(self):
        src = self.root / "tex16.png"
        out = self.root / "out"
        values = np.clip(rng.normal(30000, 9000, (H, W, 3)), 0, 65535)
        values[:, -10:, :] = 4000  # hard vertical seam across the wrap edge
        values = values.astype(np.uint16)
        save_png16(src, values)

        logs: list[str] = []
        rc = cli.process(src, out, use_detrend=False, log=logs.append)
        self.assertEqual(rc, 0)
        dest = out / src.name
        self.assertTrue(dest.exists())
        self.assertEqual(png_header(dest), (W, H, 16, 2, 0))

        arr, alpha, mode = cli.load_image(dest)
        self.assertEqual(mode, "RGB;16")
        self.assertIsNone(alpha)
        self.assertEqual(arr.shape, (H, W, 3))
        before = core.seam_score(values.astype(np.float64) / 257.0)["score"]
        after = core.seam_score(arr)["score"]
        self.assertGreater(before, 20.0)
        self.assertLess(after, before / 8.0)
        self.assertTrue(
            any(f"{src.name}: seam score" in line and ("good" in line or "fair" in line) for line in logs)
        )

        # Outside the blend band the 16-bit samples survive bit-identical.
        b = core.blend_geometry(H, W)["band"]
        interior = np.s_[b + 1 : H - b - 1, b + 1 : W - b - 1]
        np.testing.assert_array_equal(arr[interior], values[interior].astype(np.float64) / 257.0)

    def test_16_bit_rgba_keeps_mode_and_fixes_alpha(self):
        # The mode and depth are kept, and the alpha channel is fixed with
        # the same shared blend geometry as the colour channels (PR #6) —
        # not passed through unchanged. The alpha seam score must drop by
        # the same factor the colour assertions below use (the 8-bit alpha
        # test's <= 2 bound is calibrated on its 512px full ramp; this
        # fixture is a hard step on 128px, starting at 61.6).
        src = self.root / "tex16_rgba.png"
        out = self.root / "out"
        colour = np.clip(rng.normal(30000, 9000, (H, W, 3)), 0, 65535)
        colour[:, -10:, :] = 4000
        alpha = np.full((H, W), 50000, dtype=np.uint16)
        alpha[:, -10:] = 12000
        values = np.dstack([colour.astype(np.uint16), alpha])
        save_png16(src, values)

        rc = cli.process(src, out, log=lambda *_: None)
        self.assertEqual(rc, 0)
        dest = out / src.name
        self.assertEqual(png_header(dest), (W, H, 16, 6, 0))

        arr, out_alpha, mode = cli.load_image(dest)
        self.assertEqual(mode, "RGBA;16")
        self.assertIsNotNone(out_alpha)
        self.assertEqual(out_alpha.shape, (H, W))
        alpha_before = core.seam_score(alpha.astype(np.float64)[:, :, None] / 257.0)["score"]
        alpha_after = core.seam_score(out_alpha[:, :, None])["score"]
        self.assertGreater(alpha_before, 20.0)
        self.assertLess(alpha_after, alpha_before / 8.0)
        before = core.seam_score(values[:, :, :3].astype(np.float64) / 257.0)["score"]
        after = core.seam_score(arr)["score"]
        self.assertGreater(before, 20.0)
        self.assertLess(after, before / 8.0)

    def test_other_high_bit_depth_formats_stay_refused(self):
        grey_alpha = self.root / "greyalpha16.png"
        save_png16(grey_alpha, np.full((16, 16, 2), 30000, dtype=np.uint16))
        float_tiff = self.root / "float32.tiff"
        Image.fromarray(np.zeros((16, 16), dtype=np.float32)).save(float_tiff)
        for src, expected in ((grey_alpha, "unsupported 16-bit PNG"),
                              (float_tiff, "unsupported high-bit-depth image")):
            out = self.root / ("out_" + src.stem)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = cli.main(["fix", str(src), "--out", str(out)])
            self.assertEqual(rc, 2, src.name)
            self.assertIn(expected, err.getvalue(), src.name)
            self.assertNotIn("Traceback", err.getvalue(), src.name)
            self.assertFalse((out / src.name).exists(), src.name)

    def test_non_image_file_clean_error(self):
        src = self.root / "notes.txt"
        src.write_text("hello")
        err = io.StringIO()
        with redirect_stderr(err):
            rc = cli.main(["fix", str(src), "--out", str(self.root / "out")])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_folder_with_stray_file_warns_and_continues(self):
        src = self.root / "in"
        self._write_set(src)
        (src / "readme.txt").write_text("hi")
        logs: list[str] = []
        rc = cli.process(src, self.root / "out", log=logs.append)
        self.assertEqual(rc, 0)
        self.assertTrue(any("skipping non-image" in line for line in logs))


if __name__ == "__main__":
    unittest.main()
