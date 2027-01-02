"""Generate expected seam-fixing results (CPython) for the web parity run.

Usage: ../venv/bin/python tools/web_parity_expected.py > /tmp/seamproof-expected.json

The Node script tools/web_parity.mjs runs the same cases through the
browser package (docs/py/, via Pyodide: NumPy + Pillow) and requires
the exit code, stdout and stderr to match exactly, and the fixed
images to match pixel for pixel (decoded arrays are compared, not PNG
bytes — PNG encoders may compress differently; the pixels are the
product).
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from seamproof import cli  # noqa: E402

CASES = [
    {"case": "albedo", "files": {"rock_albedo.png": "examples/rock_albedo.png"},
     "argv": ["fix", "rock_albedo.png", "--out", "out"]},
    {"case": "height", "files": {"rock_height.png": "examples/rock_height.png"},
     "argv": ["fix", "rock_height.png", "--out", "out"]},
    {"case": "ground", "files": {"ground_albedo.png": "examples/ground_albedo.png"},
     "argv": ["fix", "ground_albedo.png", "--out", "out"]},
    {"case": "score-only", "files": {"rock_albedo.png": "examples/rock_albedo.png"},
     "argv": ["fix", "rock_albedo.png", "--score-only"]},
    {"case": "set",
     "files": {"rock_albedo.png": "examples/rock_albedo.png",
               "rock_height.png": "examples/rock_height.png",
               "rock_normal.png": "examples/rock_normal.png",
               "rock_roughness.png": "examples/rock_roughness.png"},
     "argv": ["fix", "setdir", "--out", "out"]},
    {"case": "not-an-image", "files": {"notes.txt": "README.md"},
     "argv": ["fix", "notes.txt", "--out", "out"]},
]

root = Path(__file__).resolve().parent.parent
out = []
for case in CASES:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        if case["case"] == "set":
            (td / "setdir").mkdir()
            for name, src in case["files"].items():
                shutil.copy(root / src, td / "setdir" / name)
        else:
            for name, src in case["files"].items():
                shutil.copy(root / src, td / name)
        old = os.getcwd()
        os.chdir(td)
        try:
            stdout, stderr = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(stderr):
                    code = cli.main(case["argv"])
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 2
            pixels = {}
            outdir = td / "out"
            if outdir.exists():
                from PIL import Image
                import numpy as np
                for f in sorted(outdir.iterdir()):
                    arr = np.asarray(Image.open(f))
                    pixels[f.name] = {
                        "shape": list(arr.shape),
                        "sha256": hashlib.sha256(
                            arr.tobytes()).hexdigest(),
                    }
        finally:
            os.chdir(old)
    out.append({"case": case["case"], "code": code,
                "stdout": stdout.getvalue(), "stderr": stderr.getvalue(),
                "pixels": pixels})
print(json.dumps(out))
