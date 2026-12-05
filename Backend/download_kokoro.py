"""Download the Kokoro TTS model files to where services/tars_voice.py loads them.

  kokoro-v0_19.onnx -> Backend/
  voices.bin        -> repo root (one level above Backend)

kokoro-onnx >= 0.4 needs the NumPy voice pack (voices.bin). The legacy
voices.json fails to load with "Failed to interpret file as a pickle", so it is
not downloaded any more.

Paths are resolved relative to this file, so it works from any directory.
"""
import os
import urllib.request

BASE_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files"

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(BACKEND_DIR)

FILES = [
    (f"{BASE_URL}/kokoro-v0_19.onnx", os.path.join(BACKEND_DIR, "kokoro-v0_19.onnx")),
    (f"{BASE_URL}/voices.bin", os.path.join(REPO_ROOT, "voices.bin")),
]


def download_file(url: str, dest: str) -> None:
    if os.path.exists(dest):
        print(f"{dest} already exists.")
        return
    print(f"Downloading {os.path.basename(dest)} from {url}...")
    # Download to a temp name first so an interrupted download never leaves a
    # truncated file that looks complete on the next run.
    partial = dest + ".part"
    urllib.request.urlretrieve(url, partial)
    os.replace(partial, dest)
    print(f"Saved {dest}")


if __name__ == "__main__":
    for url, dest in FILES:
        download_file(url, dest)
    print("Download complete.")
