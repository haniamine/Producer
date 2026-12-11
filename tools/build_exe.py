"""Build "dist\\TTS Studio\\TTS Studio.exe" with PyInstaller (one folder, no console window).

    .venv\\Scripts\\python.exe tools\\build_exe.py [--portable] [--skip-tests]

Steps: unit tests -> PyInstaller -> copy uv.exe next to the exe -> write tts-studio.root.

tts-studio.root (one line, next to the exe) points the exe at this project folder, so the build uses the same
data, queue, engines and model weights as `run.bat`. With --portable it is not written: the exe then keeps
everything (data, engines, models, output) in its own folder, so the folder can be moved elsewhere.
The engines (torch, models) are never bundled: they are installed from Settings as usual.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "TTS Studio"
DIST = ROOT / "dist"
WORK = ROOT / "build"
OUT = DIST / NAME
CACHE = ROOT / "data" / "cache"

# GUI-side code never imports these. Excluding them keeps the build small even if they exist in .venv.
EXCLUDES = ["torch", "torchaudio", "numpy", "scipy", "librosa", "transformers", "tkinter", "unittest.mock",
            "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQuick", "PySide6.QtQml",
            "PySide6.Qt3DCore", "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.QtPdf"]


def run(cmd: list[str], **kw) -> None:
    print(">", " ".join(f'"{c}"' if " " in c else c for c in cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT, **kw)


def main() -> int:
    portable = "--portable" in sys.argv
    py = sys.executable

    if "--skip-tests" not in sys.argv:
        print("== unit tests", flush=True)
        run([py, "-m", "unittest", "discover", "-s", "tests", "-q"])

    if not (ROOT / "assets" / "logo.ico").exists():
        print("== icons", flush=True)
        run([py, str(ROOT / "tools" / "make_icons.py")])

    print("== PyInstaller", flush=True)
    env = dict(os.environ)
    env["PYINSTALLER_CONFIG_DIR"] = str(CACHE / "pyinstaller")  # keep its cache on this drive
    sep = os.pathsep
    engines_src = WORK / "engines-src"  # engine scripts without __pycache__
    if engines_src.exists():
        shutil.rmtree(engines_src)
    shutil.copytree(ROOT / "app" / "engines", engines_src,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    args = [
        py, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir",
        "--name", NAME,
        "--icon", str(ROOT / "assets" / "logo.ico"),
        "--distpath", str(DIST), "--workpath", str(WORK / "pyinstaller"), "--specpath", str(WORK),
        "--paths", str(ROOT),
        "--collect-submodules", "app",
        "--add-data", f"{ROOT / 'assets'}{sep}assets",
        "--add-data", f"{engines_src}{sep}app/engines",
    ]
    for m in EXCLUDES:
        args += ["--exclude-module", m]
    args.append(str(ROOT / "tools" / "entry.py"))
    run(args, env=env)

    exe = OUT / f"{NAME}.exe"
    if not exe.exists():
        print(f"Build failed: {exe} was not produced.")
        return 1

    uv = Path(py).with_name("uv.exe")
    if uv.exists():
        shutil.copy2(uv, OUT / "uv.exe")
        print(f"copied {uv.name} (creates engine environments)")
    else:
        print("warning: uv.exe not found in .venv - the exe will need Python 3.12 installed to create engines")

    marker = OUT / "tts-studio.root"
    if portable:
        marker.unlink(missing_ok=True)
        print("portable build: data, engines and models will live next to the exe")
    else:
        marker.write_text(str(ROOT) + "\n", encoding="utf-8")
        print(f"tts-studio.root -> {ROOT} (shares data, engines and models with run.bat)")

    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"\nBuilt {exe}  ({size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
