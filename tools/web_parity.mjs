// Web parity: run the shipped browser package (docs/py/) under Pyodide
// (Node) over the same cases as tools/web_parity_expected.py and compare
// exit code, stdout, stderr exactly, plus the fixed images pixel for
// pixel (decoded-array hashes, not PNG bytes).
// Usage: PYODIDE_DIR=/path/to/node_modules/pyodide node tools/web_parity.mjs /tmp/seamproof-expected.json
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const dir = process.env.PYODIDE_DIR;
if (!dir) { console.error("set PYODIDE_DIR"); process.exit(2); }
const { loadPyodide } = await import(pathToFileURL(dir + "/pyodide.mjs").href);
const pyodide = await loadPyodide({ indexURL: dir + "/" });
await pyodide.loadPackage(["numpy", "Pillow"]);

pyodide.FS.mkdir("/pkg"); pyodide.FS.mkdir("/pkg/seamproof");
for (const f of ["__init__.py", "__main__.py", "cli.py", "core.py"]) {
  pyodide.FS.writeFile("/pkg/seamproof/" + f, readFileSync("docs/py/seamproof/" + f, "utf8"));
}
pyodide.runPython("import sys; sys.path.insert(0, '/pkg')");

const CASES = [
  { case: "albedo", files: { "rock_albedo.png": "examples/rock_albedo.png" }, argv: ["fix", "rock_albedo.png", "--out", "out"] },
  { case: "height", files: { "rock_height.png": "examples/rock_height.png" }, argv: ["fix", "rock_height.png", "--out", "out"] },
  { case: "ground", files: { "ground_albedo.png": "examples/ground_albedo.png" }, argv: ["fix", "ground_albedo.png", "--out", "out"] },
  { case: "score-only", files: { "rock_albedo.png": "examples/rock_albedo.png" }, argv: ["fix", "rock_albedo.png", "--score-only"] },
  { case: "set", files: { "rock_albedo.png": "examples/rock_albedo.png", "rock_height.png": "examples/rock_height.png", "rock_normal.png": "examples/rock_normal.png", "rock_roughness.png": "examples/rock_roughness.png" }, argv: ["fix", "setdir", "--out", "out"], setdir: true },
  { case: "not-an-image", files: { "notes.txt": "README.md" }, argv: ["fix", "notes.txt", "--out", "out"] },
];

const expected = JSON.parse(readFileSync(process.argv[2], "utf8"));
let fail = 0, ci = 0;
for (const c of CASES) {
  const want = expected.find((e) => e.case === c.case);
  const cdir = "/case" + (ci++);
  pyodide.FS.mkdir(cdir);
  if (c.setdir) pyodide.FS.mkdir(cdir + "/setdir");
  for (const [name, src] of Object.entries(c.files)) {
    pyodide.FS.writeFile(cdir + (c.setdir ? "/setdir/" : "/") + name, readFileSync(src));
  }
  pyodide.globals.set("argv", c.argv);
  const got = JSON.parse(pyodide.runPython([
    "import io, json, os, contextlib, hashlib",
    "os.chdir(" + JSON.stringify(cdir) + ")",
    "from seamproof import cli",
    "_o, _e = io.StringIO(), io.StringIO()",
    "try:",
    "    with contextlib.redirect_stdout(_o), contextlib.redirect_stderr(_e):",
    "        _code = cli.main([str(x) for x in argv.to_py()])",
    "except SystemExit as _x:",
    "    _code = _x.code if isinstance(_x.code, int) else 2",
    "_pixels = {}",
    "if os.path.isdir('out'):",
    "    from PIL import Image",
    "    import numpy as np",
    "    for _n in sorted(os.listdir('out')):",
    "        _a = np.asarray(Image.open('out/' + _n))",
    "        _pixels[_n] = {'shape': list(_a.shape), 'sha256': hashlib.sha256(_a.tobytes()).hexdigest()}",
    "json.dumps({'code': _code, 'stdout': _o.getvalue(), 'stderr': _e.getvalue(), 'pixels': _pixels})",
  ].join("\n")));
  const diffs = [];
  if (got.code !== want.code) diffs.push(`code ${want.code} vs ${got.code}`);
  if (got.stdout !== want.stdout) diffs.push("stdout");
  if (got.stderr !== want.stderr) diffs.push("stderr");
  if (JSON.stringify(got.pixels) !== JSON.stringify(want.pixels)) diffs.push("pixels");
  if (diffs.length) {
    fail++;
    console.log("MISMATCH " + c.case + ": " + diffs.join(", "));
    if (diffs.includes("stdout")) { console.log("  stdout cpython:", JSON.stringify(want.stdout)); console.log("  stdout pyodide:", JSON.stringify(got.stdout)); }
    if (diffs.includes("stderr")) { console.log("  stderr cpython:", JSON.stringify(want.stderr)); console.log("  stderr pyodide:", JSON.stringify(got.stderr)); }
    if (diffs.includes("pixels")) { console.log("  pixels cpython:", JSON.stringify(want.pixels)); console.log("  pixels pyodide:", JSON.stringify(got.pixels)); }
  }
}
console.log(`web parity: ${CASES.length - fail}/${CASES.length} cases match`);
process.exit(fail ? 1 : 0);
