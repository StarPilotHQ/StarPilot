"""Stage the Phase 0 probe in a new local directory (run from the repository root)."""

import argparse
import hashlib
import json
import shutil
import subprocess
import urllib.request
from pathlib import Path

SNPE_REV = "420d6f0d5e^"
MODEL_REV = "876f192112^"
SNPE = "third_party/snpe"
LFS = "https://gitlab.com/commaai/openpilot-lfs.git/info/lfs/objects/batch"


def git(*args: str) -> bytes:
  return subprocess.check_output(["git", *args])


def fetch_asset(revision: str, path: str, dest: Path) -> None:
  lines = git("show", f"{revision}:{path}").decode().splitlines()
  digest = lines[1].removeprefix("oid sha256:")
  size = int(lines[2].removeprefix("size "))
  cache = Path(git("rev-parse", "--git-path", "lfs/objects").decode().strip()) / digest[:2] / digest[2:4] / digest
  if cache.is_file():
    data = cache.read_bytes()
  else:
    body = json.dumps({"operation": "download", "objects": [{"oid": digest, "size": size}]}).encode()
    media = "application/vnd.git-lfs+json"
    request = urllib.request.Request(LFS, body, {"Content-Type": media, "Accept": media})
    with urllib.request.urlopen(request, timeout=60) as response:
      action = json.load(response)["objects"][0]["actions"]["download"]
    with urllib.request.urlopen(urllib.request.Request(action["href"], headers=action.get("header", {})), timeout=60) as response:
      data = response.read()
  if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
    raise ValueError(f"Unexpected contents for {path}")
  (dest / Path(path).name).write_bytes(data)


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("directory", type=Path)
  parser.add_argument("--rpc", type=Path, default=Path("starpilot/assets/vision_models/libcdsprpc.so"))
  args = parser.parse_args()
  args.directory.mkdir()
  shutil.copyfile(args.rpc, args.directory / "libcdsprpc.so")
  shutil.copyfile(args.rpc.with_name("libcdsp_default_listener.so"), args.directory / "libcdsp_default_listener.so")
  for name in ("run_probe.sh", "with_listener.sh", "probe.cc", "vision_runner.cc", "replay_net.py", "replay_signs.py"):
    source = Path("openpilot/starpilot/vision_dsp.py") if name == "replay_net.py" else Path("tools/dsp") / name
    shutil.copy2(source, args.directory / name)
  shutil.copytree("starpilot/assets/vision_models/signs", args.directory / "signs")
  for path in git("ls-tree", "-r", "--name-only", SNPE_REV, f"{SNPE}/include").decode().splitlines():
    target = args.directory / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(git("show", f"{SNPE_REV}:{path}"))
  for name in ("libSNPE.so", "libsnpe_dsp_domains_v2.so", "libhta.so", "libsnpe_dsp_v65_domains_v2_skel.so"):
    shutil.copyfile(Path("starpilot/assets/vision_models") / name, args.directory / name)
  fetch_asset(MODEL_REV, "selfdrive/modeld/models/dmonitoring_model_q.dlc", args.directory)


if __name__ == "__main__":
  main()
