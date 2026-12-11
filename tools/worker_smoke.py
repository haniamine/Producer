"""Talk to the Qwen3-TTS worker directly over its JSON-lines protocol (no GUI).

Checks: ready, info, list_voices, generate, cancel mid-generation, bad input, generation after cancel.
Run: .venv\\Scripts\\python.exe -u tools\\worker_smoke.py <out-dir>
"""
from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.adapters.registry import get  # noqa: E402
from app.core.installer import engine_env  # noqa: E402
from app.paths import DEFAULT_MODELS_DIR  # noqa: E402


def main() -> int:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    a = get("qwen3-tts-1.7b")
    import os
    env = {**os.environ, **engine_env()}
    p = subprocess.Popen([str(a.venv_python()), "-u", str(a.worker_script())], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8", errors="replace")
    msgs: "queue.Queue[dict]" = queue.Queue()
    threading.Thread(target=lambda: [msgs.put(json.loads(l)) for l in p.stdout if l.strip()], daemon=True).start()
    err_lines: list[str] = []
    threading.Thread(target=lambda: [err_lines.append(l.rstrip()) for l in p.stderr], daemon=True).start()

    def send(obj):
        p.stdin.write(json.dumps(obj) + "\n")
        p.stdin.flush()

    def wait(rid=None, timeout=600, on_progress=None):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                m = msgs.get(timeout=1)
            except queue.Empty:
                if p.poll() is not None:
                    raise RuntimeError("worker died:\n" + "\n".join(err_lines[-30:]))
                continue
            if m.get("type") == "progress":
                if on_progress:
                    on_progress(m)
                continue
            if rid is None or m.get("id") == rid:
                return m
        raise TimeoutError(rid)

    results = []

    def check(name, ok, info=""):
        results.append((name, ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {info}", flush=True)

    m = wait()
    check("ready", m.get("type") == "ready", str(m))
    send({"id": "i1", "cmd": "info"})
    m = wait("i1")
    check("info", m["type"] == "result" and m["data"].get("cuda"), json.dumps(m.get("data")))
    cv = str(a.model_path(DEFAULT_MODELS_DIR, "custom_voice"))
    send({"id": "v1", "cmd": "list_voices", "model_path": cv})
    m = wait("v1")
    speakers = [s["id"] for s in m["data"]["speakers"]] if m["type"] == "result" else []
    check("list_voices", "ryan" in speakers, f"{speakers} langs={m.get('data', {}).get('languages')}")

    base = dict(variant="custom_voice", model_path=cv, device="cuda", dtype="bfloat16", language="English",
                gen={}, format="wav", sample_rate=None)
    t = time.time()
    send({"id": "g1", "cmd": "generate", **base, "text": "Testing one, two, three. The worker is alive.",
          "speaker": "ryan", "instruct": "", "seed": 7, "output_path": str(out / "smoke-ryan.wav")})
    m = wait("g1")
    check("generate", m["type"] == "result", json.dumps(m.get("data") or m)[:600])
    print(f"   wall {time.time() - t:.1f}s", flush=True)

    # cancel mid-generation
    long_text = " ".join(["This is a deliberately long sentence that keeps the model busy for a while."] * 8)
    prog = []
    send({"id": "g2", "cmd": "generate", **base, "text": long_text, "speaker": "serena", "instruct": "",
          "seed": 1, "output_path": str(out / "smoke-cancel.wav")})

    def on_prog(msg):
        prog.append(msg)
        if msg.get("audio_seconds", 0) >= 2.0 and not getattr(on_prog, "sent", False):
            on_prog.sent = True
            on_prog.t = time.time()
            send({"cmd": "cancel", "target": "g2"})

    m = wait("g2", on_progress=on_prog)
    stop_lat = time.time() - getattr(on_prog, "t", time.time())
    check("cancel mid-generation", m["type"] == "error" and m.get("code") == "cancelled" and not (out / "smoke-cancel.wav").exists(),
          f"progress msgs={len(prog)}, stopped {stop_lat:.2f}s after cancel, reply={m}")

    send({"id": "b1", "cmd": "generate", **base, "text": "hello", "speaker": "nobody_here", "instruct": "",
          "seed": 1, "output_path": str(out / "smoke-bad.wav")})
    m = wait("b1")
    check("bad speaker -> error", m["type"] == "error" and m.get("code") == "bad_input", m.get("message", "")[:200])

    send({"id": "g3", "cmd": "generate", **base, "text": "Still working after the cancel.", "speaker": "aiden",
          "instruct": "Very happy and excited.", "seed": -1, "output_path": str(out / "smoke-after.wav")})
    m = wait("g3")
    check("generate after cancel (warm model)", m["type"] == "result" and m["data"]["load_seconds"] == 0,
          json.dumps(m.get("data") or m)[:400])

    send({"cmd": "shutdown"})
    p.wait(30)
    check("clean shutdown", p.returncode == 0, f"rc={p.returncode}")
    ok = all(r[1] for r in results)
    print("ALL PASS" if ok else "SOME FAILED", flush=True)
    if not ok:
        print("\n".join(err_lines[-40:]))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
