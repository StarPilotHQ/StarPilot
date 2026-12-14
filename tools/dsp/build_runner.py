"""Build the ARM64 vision_runner into the bundled vision_models directory (run from the repository root).

Needs Docker with an arm64 image that provides clang++ on Ubuntu 24.04 (AGNOS 20). The SNPE headers come from the
historical source revision pinned in prepare_probe.py; libSNPE.so is the bundled copy the runner is linked against.
"""

import argparse
import subprocess
import tempfile
from pathlib import Path

from prepare_probe import SNPE, SNPE_REV, git

ASSETS = Path("starpilot/assets/vision_models")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--image", default="openpilot-local-arm64-builder:latest")
  parser.add_argument("--output", type=Path, default=ASSETS / "vision_runner")
  args = parser.parse_args()
  root = Path.cwd().resolve()
  with tempfile.TemporaryDirectory() as scratch:
    include = Path(scratch)
    for path in git("ls-tree", "-r", "--name-only", SNPE_REV, f"{SNPE}/include").decode().splitlines():
      target = include / path
      target.parent.mkdir(parents=True, exist_ok=True)
      target.write_bytes(git("show", f"{SNPE_REV}:{path}"))
    out = Path(scratch) / "vision_runner"
    subprocess.check_call([
      "docker", "run", "--rm", "--platform", "linux/arm64",
      "-v", f"{root / 'tools/dsp'}:/src:ro", "-v", f"{root / ASSETS}:/snpe:ro", "-v", f"{include / SNPE / 'include'}:/inc:ro",
      "-v", f"{scratch}:/out", args.image,
      "bash", "-c", "clang++ -O2 -std=c++14 -I/inc /src/vision_runner.cc -L/snpe -lSNPE -ldl -o /out/vision_runner && strip --strip-debug /out/vision_runner"])
    args.output.write_bytes(out.read_bytes())
  args.output.chmod(0o755)
  print(f"wrote {args.output}")


if __name__ == "__main__":
  main()
