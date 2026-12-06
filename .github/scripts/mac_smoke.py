"""Smoke test for TARS on macOS, run by .github/workflows/mac.yml.

  mac_smoke.py progress SETUP_OUTPUT   check setup.sh's ##TARS progress lines
  mac_smoke.py backend ROOT            TARS's tools and Mac scripting, from ROOT

Run the backend check with the installed copy's own Python
(ROOT/.venv/bin/python), after setup.sh has installed it there.
"""
import json
import os
import subprocess
import sys


def check_progress(path: str) -> None:
    events = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("##TARS "):
                events.append(json.loads(line[7:]))  # must be valid JSON
    steps = [e["n"] for e in events if e["type"] == "step"]
    assert steps == list(range(1, 10)), f"steps reported: {steps}"
    assert not [e for e in events if e["type"] == "error"], "setup reported an error"
    assert events[-1]["type"] == "done", f"last event: {events[-1]}"
    for e in events:
        if e["type"] == "progress":
            assert e["pct"] == -1 or 0 <= e["pct"] <= 100.5, e
    print(f"progress: {len(events)} events, 9 steps, done")


def check_backend(root: str) -> None:
    backend = os.path.join(root, "Backend")
    sys.path.insert(0, backend)
    os.chdir(backend)

    from services.tools import registry  # noqa: E402  (imports every tool module)
    import services.tools  # noqa: F401,E402
    from services import ducking  # noqa: E402
    from services.macos import run_jxa  # noqa: E402
    from services.tools import desktop  # noqa: E402

    names = sorted(registry.all_tools())
    print(f"tools: {len(names)}")
    assert len(names) >= 37, names

    # Shortcuts parse into what System Events expects.
    assert desktop._mac_combo("cmd+shift+t") == {"char": "t", "mods": ["command down", "shift down"]}
    assert desktop._mac_combo("enter") == {"code": 36, "mods": []}
    assert desktop._keys_risk({"keys": "command+q"}), "cmd+q must ask first"
    assert desktop._keys_risk({"keys": "alt+f4"}), "alt+f4 must ask first"
    assert not desktop._keys_risk({"keys": "cmd+c"})

    # The Mac scripts compile and run. The build machine may not grant
    # Accessibility, so a permission error is fine; a script error is not.
    for name, script, arg in (
        ("window list", desktop._MAC_LIST, None),
        ("keyboard", desktop._MAC_KEYS, []),
        ("browser volume", ducking._MAC_TABS, ducking._MAC_RESTORE_JS),
    ):
        ok, out = run_jxa(script, arg, timeout=60)
        print(f"{name}: {'ok' if ok else 'error'}: {out[:300]}")
        assert ok or not any(s in out for s in ("SyntaxError", "TypeError", "ReferenceError", "-2700")), out

    # Screen capture works (it may be a blank image without the Screen
    # Recording permission, which still proves the code path).
    import mss  # noqa: E402

    with mss.mss() as sct:
        shot = sct.grab(sct.monitors[1])
        print(f"screenshot: {shot.size}")

    # The speech, voice and wake-word models load.
    from services import voiceid  # noqa: E402

    assert voiceid._get_extractor() is not None, "voice ID model didn't load"
    assert voiceid._get_spotter() is not None, "wake word model didn't load"
    print("voice ID and wake word: loaded")
    out = subprocess.run([sys.executable, "-c", "import faster_whisper, kokoro_onnx, sherpa_onnx, playwright"],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    print("packages: ok")


if __name__ == "__main__":
    if sys.argv[1] == "progress":
        check_progress(sys.argv[2])
    else:
        check_backend(sys.argv[2])
