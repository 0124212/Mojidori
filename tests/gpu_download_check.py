"""Fetch the real NVIDIA library the way the app does and check that it loads.
Used by CI (about 570 MB of download); not collected by pytest.

    python tests/gpu_download_check.py

A runner has no NVIDIA card, so this cannot transcribe on one. It does prove
the parts that can break without one: the pinned download still exists and
matches its checksum, the libraries unpack, the operating system can load
them from the app's folder, and they export what the engine calls.
"""

import ctypes
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["MOJIDORI_HOME"] = tempfile.mkdtemp(prefix="mojidori-gpu-home-")
os.environ["MOJIDORI_SUPPORT"] = tempfile.mkdtemp(prefix="mojidori-gpu-support-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gpu  # noqa: E402

# What CTranslate2 looks up in cuBLAS (from its own source).
SYMBOLS = ["cublasCreate_v2", "cublasDestroy_v2", "cublasSgemm_v2", "cublasGemmEx",
           "cublasSgemmStridedBatched", "cublasGemmStridedBatchedEx", "cublasSetStream_v2"]


def main() -> int:
    pkg = gpu.package()
    assert pkg, f"no download for {gpu._platform_key()}"
    print(f"Fetching cuBLAS {gpu.CUBLAS_VERSION} for {gpu._platform_key()} "
          f"({pkg['size'] / 1e6:.0f} MB)…", flush=True)
    started = time.time()
    assert gpu.installer.start()
    shown = -1
    while gpu.installer.busy:
        time.sleep(1)
        state = gpu.installer.snapshot()
        percent = int(state["done"] / state["total"] * 10) * 10 if state["total"] else 0
        if (state["state"], percent) != shown:
            shown = (state["state"], percent)
            print(f"  {state['state']} {percent}%", flush=True)
    state = gpu.installer.snapshot()
    assert state["state"] == "idle", state
    assert gpu.installed(), "the libraries are not all there"
    files = gpu._library_files()
    for f in files:
        print(f"  {f.name}  {f.stat().st_size / 1e6:.0f} MB")
    print(f"Done in {time.time() - started:.0f} s")

    assert gpu._load(files), "the operating system could not load the libraries"
    library = ctypes.CDLL(gpu.SYSTEM_LIBRARY)  # by bare name, as the engine asks for it
    missing = [name for name in SYMBOLS if not hasattr(library, name)]
    assert not missing, f"cuBLAS does not export {missing}"
    print(f"{gpu.SYSTEM_LIBRARY} loads by name and exports what the engine calls.")

    assert gpu.installer.remove()
    assert not gpu.installed()
    print("\nGraphics card download check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
