"""Parked native port preparation and one-attempt, restart-only activation."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time

from openpilot.starpilot.galaxy import zerog_trust as trust
from openpilot.starpilot.galaxy.zerog_source import git
from openpilot.starpilot.software import zerog_compat as compat
from openpilot.starpilot.zerog import ROOT, read_state, safe_mode, start_attempt, sync_dir

DBC = "opendbc_repo/opendbc"
PROVIDER_MESSAGE = "Requires Konik. Select it in Data & Connections, then reboot while parked before enabling this module."
MAX_SOURCE = 8 * 1024 * 1024


def require(condition, message):
  if not condition:
    raise ValueError(message)


def provider_ready(item):
  if "requiredProvider" not in item or item.get("kind") == "Source":
    return True
  try:
    from openpilot.starpilot.connect import provider
    status = provider.configuration()
    return (item["requiredProvider"] == status["active"] == status["selected"] == "konik" and
            not (provider.root_path() / "switch.json").exists())
  except (OSError, KeyError, TypeError, ValueError):
    return False


def selected(state):
  return next((i for i in state["installed"] if i.get("slot") and i["enabled"]), None)


def summary(state):
  meta = state.get("native", {})
  item = selected(state) or {}
  good = meta.get("good") or {}
  trial = meta.get("trial")
  return {"pending": bool(trial) or item.get("slot") != good.get("slot"), "trial": bool(trial and item),
          "message": meta.get("message", ""), "active": good.get("name", ""), "panda": item.get("build", "")}


def approval(item):
  pin = trust.approval(item)
  require(pin and pin.get("native"), "No native approval for this version. Check for a StarPilot update.")
  return pin["native"]


def tree_digest(directory):
  sha = hashlib.sha256()
  for path in sorted(directory.rglob("*")):
    require(not path.is_symlink(), "Unexpected link in the port")
    if path.is_file():
      sha.update(path.relative_to(directory).as_posix().encode() + b"\0")
      sha.update(hashlib.sha256(path.read_bytes()).digest())
  return sha.hexdigest()


def check_slot(root, item):
  require(provider_ready(item), PROVIDER_MESSAGE)
  rule = approval(item)
  slot = item["slot"]
  require(re.fullmatch("[a-f0-9]{64}", slot), "Invalid port slot")
  folder = root / "ports" / slot
  require(folder.is_dir() and not folder.is_symlink() and tree_digest(folder) == slot, "Port files changed or are missing")
  require(rule["opendbc"] == item["tree"] == compat.local_reader(compat.REPO)("rev-parse", "HEAD:" + DBC).strip(),
          "This port needs a rebuild for the installed StarPilot version")
  return folder


def run_child(args, cwd, env, allowed, timeout):
  with tempfile.TemporaryFile() as log:
    with subprocess.Popen(args, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True) as process:
      try:
        end = time.monotonic() + timeout
        while process.poll() is None:
          require(allowed(), "Build stopped. Check parked state and sign-in.")
          require(time.monotonic() < end, "Port build timed out")
          time.sleep(.2)
        if process.returncode:
          log.seek(max(0, log.tell() - 1024))
          print(log.read().decode(errors="replace"), file=sys.stderr)
          raise ValueError("Port checks or Panda build failed. The previous install is unchanged.")
      finally:
        if process.poll() is None:
          try:
            os.killpg(process.pid, signal.SIGKILL)
          except ProcessLookupError:
            pass
          process.wait()


def preflight(platforms, dashcam):
  import opendbc
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.values import PLATFORMS
  from openpilot.starpilot.vehicle_selection import choices
  require(Path(opendbc.__file__).resolve().is_relative_to(Path.cwd() / DBC), "Wrong opendbc import")
  available = {c.platform for c in choices()}
  require(platforms and set(platforms) <= available, "The port did not register every vehicle")
  for name in platforms:
    interface = interfaces[name]
    cp = interface.get_non_essential_params(name)
    require(name in PLATFORMS and cp.carFingerprint == name and cp.dashcamOnly == dashcam, "Unexpected vehicle configuration")
    interface(cp)


def build_panda(work, env, allowed, profile):
  # Keep the release images intact. A build check is never a flash authorization.
  target = "board/obj/" + profile + ".bin.signed"
  require(profile in ("panda_h7", "panda", "panda_paired"), "Unknown Panda profile")
  shutil.rmtree(work / "panda/board/obj", ignore_errors=False)
  run_child(["nice", "-n", "15", "scons", "-Q", "-j2", "-s", target], work / "panda", env, allowed, 180)
  image = work / "panda" / target
  require(image.is_file() and 128 < image.stat().st_size <= 2**20, "Missing or invalid Panda build")
  return hashlib.sha256(image.read_bytes()).hexdigest()


def stage(root, item, get, allowed, *, rebuild=False, profile=None):
  from openpilot.starpilot.galaxy.zerog import digest, raw_url
  require(provider_ready(item), PROVIDER_MESSAGE)
  rule = approval(item)
  repo = compat.REPO
  reader = compat.local_reader(repo)
  head = reader("rev-parse", "HEAD").strip()
  require(reader("rev-parse", head + ":" + DBC).strip() == rule["opendbc"], "Port base changed. Check for a compatible package.")
  require(not item.get("deleted") and item["size"] <= MAX_SOURCE, "Unsupported port size or deletions")
  ports = root / "ports"
  ports.mkdir(mode=0o700, exist_ok=True)
  require(not ports.is_symlink() and shutil.disk_usage(ports).free > 256 * 1024**2, "Free at least 256 MB before building")
  with tempfile.TemporaryDirectory(dir=ports) as tmp:
    work = Path(tmp)
    dest = work / "slot"
    dest.mkdir()
    trees = [DBC, "panda", "upstream-sync.json"] if rebuild else [DBC]
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", head, "--", *trees))) as archive:
      archive.extractall(dest, filter="data")
    for entry in item["files"]:
      name = entry["path"]
      if name.startswith("pictures/"):
        continue
      require(name.startswith((DBC + "/car/", DBC + "/dbc/")) and name.endswith((".py", ".toml", ".dbc")) and
              all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", part) for part in name.split("/")), "Unsupported native file")
      path = dest / name
      require(not path.exists() or name in item["requires"], "Port must pin each file it replaces")
      raw = get(raw_url(item, f'modules/{item["id"]}/files/{name}'), entry["size"])
      require(len(raw) == entry["size"] and digest(raw) == entry["sha256"], "Port download failed its integrity check")
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_bytes(raw)
    env = {"PATH": os.environ["PATH"], "HOME": tmp, "PYTHONPATH": os.pathsep.join(str(p) for p in (dest / "opendbc_repo", repo)),
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "OPENBLAS_NUM_THREADS": "1", "PARAMS_ROOT": str(work / "params")}
    run_child([sys.executable, "-B", "-m", __name__, "check", json.dumps(rule["platforms"]), json.dumps(rule["dashcam"])],
              dest, env, allowed, 45)
    if rebuild:
      if profile is None:
        from openpilot.common.hardware import HARDWARE
        model = HARDWARE.get_device_type()
        require(model in ("tici", "tizi", "mici"), "Unsupported Panda hardware")
        profile = "panda_h7" if model != "tici" else "panda_paired" if Path("/data/starpilot-c3-paired").is_file() else "panda"
      env.update(GIT_DIR=reader("rev-parse", "--absolute-git-dir").strip(), GIT_WORK_TREE=str(dest), GIT_OPTIONAL_LOCKS="0")
      item["build"] = profile + " · " + build_panda(dest, env, allowed, profile)
      shutil.rmtree(dest / "panda")
      (dest / "upstream-sync.json").unlink()
    require(allowed() and reader("rev-parse", "HEAD").strip() == head, "StarPilot or parked state changed during installation")
    item["tree"] = rule["opendbc"]
    item["slot"] = tree_digest(dest)
    item["platforms"] = rule["platforms"]
    path = ports / item["slot"]
    if path.exists():
      check_slot(root, item)
    else:
      os.replace(dest, path)


def write_state(root, state):
  from openpilot.starpilot.galaxy.zerog import save, encode
  save(root / "state.json", encode(state), lambda: True)
  sync_dir(root)


def activate(root):
  """Called by the trusted launcher before manager or any port imports."""
  if safe_mode(root):
    return None
  state = read_state(root)
  # The launcher runs before manager applies any pending provider change.
  blocked = [i for i in state["installed"] if i["enabled"] and not i.get("slot") and not provider_ready(i)]
  if blocked:
    from openpilot.starpilot.galaxy.zerog import resolve
    for package in blocked:
      package["enabled"] = False
    state["active"] = resolve(state["installed"])
    state.setdefault("native", {})["message"] = "ZeroG disabled modules that require Konik."
    write_state(root, state)
  item = selected(state)
  meta = state.setdefault("native", {})
  good = meta.get("good")
  if not item:
    if good or meta.get("trial"):
      state["native"] = {"message": "Original StarPilot vehicle support restored."}
      write_state(root, state)
    return None
  try:
    require(not meta.get("trial"), "The previous start did not finish")
    slot = check_slot(root, item)
    if not good or item["slot"] != good["slot"]:
      meta.update(trial=item["slot"], message="Checking the new port on this start.")
      write_state(root, state)
    return slot
  except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
    reason = str(error)[:160]
    fallback = None
    if good and (good["source"], good["id"]) != (item["source"], item["id"]):
      good = None
    if good:
      try:
        fallback = check_slot(root, good)
      except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        good = None
    if good:
      state["installed"][state["installed"].index(item)] = good
    else:
      item["enabled"] = False
    restored = "the previous port" if good else "original StarPilot vehicle support"
    state["native"] = {"good": good, "message": f"{reason}. Restored {restored}."}
    write_state(root, state)
    return fallback


def confirm(root, slot):
  with compat.exclusive(ValueError):
    state = read_state(root)
    item = selected(state)
    if item and state.get("native", {}).get("trial") == slot == item["slot"]:
      state["native"] = {"good": copy.deepcopy(item), "message": "Port started successfully."}
      write_state(root, state)


if __name__ == "__main__":
  if sys.argv[1] == "check":
    preflight(json.loads(sys.argv[2]), json.loads(sys.argv[3]))
  elif sys.argv[1] == "boot":
    with compat.exclusive(ValueError):
      token = start_attempt(ROOT)
      active = activate(ROOT)
      if token:
        print(token, active.name if active else "")
