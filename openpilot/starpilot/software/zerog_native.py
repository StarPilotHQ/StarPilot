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
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

from openpilot.starpilot.galaxy import zerog_trust as trust
from openpilot.starpilot.galaxy.zerog_source import BOARD_MAIN, check_board_startup, controller, git, validate_payload, validate_text as validate_text
from openpilot.starpilot.software import zerog_compat as compat, zerog_registry as registry, zerog_system
from openpilot.starpilot.zerog import ROOT, read_state, safe_mode, start_attempt, sync_dir

DBC = "opendbc_repo/opendbc"
PROVIDER_MESSAGE = "Requires Konik. Select it in Data & Connections, then reboot while parked before enabling this module."
MAX_SOURCE = 8 * 1024 * 1024
MAX_SYSTEM_SOURCE = 32 * 1024 * 1024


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


def validate_port(item):
  rule = item["port"]
  system = type(rule) is dict and rule.get("system") is True
  fields = {"platforms", "dashcam", "firmware"} | ({"system"} if system else set())
  if system and "safetyMode" in rule:
    fields.add("safetyMode")
    require(type(rule["safetyMode"]) is str and bool(rule.get("firmware")), "A new safety mode requires Panda firmware")
  require(type(rule) is dict and set(rule) == fields, "Invalid external port")
  platforms = rule["platforms"]
  require(type(rule["dashcam"]) is bool and type(platforms) is list and len(platforms) <= 64 and
          all(type(v) is str and re.fullmatch(r"[A-Z0-9_]{1,96}", v) for v in platforms) and
          len(set(platforms)) == len(platforms), "Invalid port platforms")
  images = rule["firmware"]
  require(type(images) is dict and len(images) <= 6, "Invalid Panda targets")
  for profile, sha in images.items():
    require(valid_profile(profile) and type(sha) is str and re.fullmatch("[a-f0-9]{64}", sha), "Invalid Panda build receipt")
  require(not item.get("deleted") and item.get("experimental") is True, "External ports require experimental source without deletions")
  paths = [f["path"] for f in item["files"] if not f["path"].startswith("pictures/")]
  registry.validate(rule.get("safetyMode"), paths, item.get("requires", {}))
  if not platforms:
    require(system and not rule["dashcam"] and not images and all(p.startswith((
      "openpilot/starpilot/ui/", "openpilot/starpilot/galaxy/", "openpilot/selfdrive/assets/", "openpilot/selfdrive/ui/",
      "openpilot/system/ui/")) for p in paths), "Provide a platform for vehicle, service or firmware changes")
  require(not any(p.endswith(".wav") and p in item.get("requires", {}) for p in paths), "Add a new sound instead of replacing a release alert")
  accepts = zerog_system.supported if system else supported
  require(paths and all(accepts(path, bool(images)) for path in paths), "Unsupported external port file or missing firmware receipt")
  require(all(p in item.get("requires", {}) for p in paths if p == BOARD_MAIN or (not system and controller(p))),
          "Pin each shared controller and board startup file to the release")
  return rule


def valid_profile(profile):
  return re.fullmatch(r"panda(?:_h7|_paired)?(?:_remote|_hkg_remote|_tesla_wake)?(?:_can_ignition_only)?", profile)


def supported(path, firmware):
  if not all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", part) for part in path.split("/")):
    return False
  if path.startswith((DBC + "/car/", DBC + "/dbc/")):
    return path.endswith((".py", ".toml", ".dbc", ".json", ".csv"))
  if controller(path) or path == DBC + "/can/dbc.py" or re.fullmatch(
      r"openpilot/starpilot/car/[a-z0-9_]+/(?:[a-zA-Z0-9_]+[.]py|[a-zA-Z0-9_][a-zA-Z0-9_.-]*[.](?:json|csv|toml))", path):
    return True
  return firmware and (path == BOARD_MAIN or bool(re.fullmatch(DBC + r"/safety/(?:modes/[a-z0-9_]+|ignition)[.]h", path)))


def approval(item):
  if "port" in item:
    require(item["kind"] == "Port" and item.get("consent") == item["manifest"] and
            re.fullmatch("[a-f0-9]{64}", item["manifest"]), "Local authorization required for this port")
    return validate_port(item)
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
  checksum = zerog_system.digest if rule.get("system") else tree_digest
  require(folder.is_dir() and not folder.is_symlink() and checksum(folder) == slot, "Port files changed or are missing")
  reader = compat.local_reader(compat.REPO)
  if "port" in item:
    require(reader("rev-parse", "HEAD").strip() == item["base"], "StarPilot changed. Rebuild the port for this version.")
  require(rule.get("opendbc", item["tree"]) == item["tree"] == reader("rev-parse", "HEAD:" + DBC).strip(),
          "This port needs a rebuild for the installed StarPilot version")
  return folder


def run_child(args, cwd, env, allowed, timeout, *, private=False):
  with tempfile.TemporaryFile() as log:
    with subprocess.Popen(args, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True) as process:
      try:
        end = time.monotonic() + timeout
        while process.poll() is None:
          require(allowed(), "Build stopped. Check parked state and sign-in.")
          require(time.monotonic() < end, "Port build timed out")
          time.sleep(.2)
        if process.returncode:
          if private:
            raise ValueError("Module request failed")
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


def module_request(payload, allowed, root=ROOT):
  slot = os.environ.get("STARPILOT_ZEROG_SLOT", "")
  require(re.fullmatch("[a-f0-9]{64}", slot), "No active system package")
  folder = root / "ports" / slot
  require(Path(__file__).resolve() == folder / "openpilot/starpilot/software/zerog_native.py", "Wrong system slot")
  state = read_state(root)
  item = selected(state)
  good = state.get("native", {}).get("good") or {}
  require(item and item["id"] == payload["id"] and slot == item["slot"] == good.get("slot") and
          good.get("manifest") == item.get("manifest") and not state["native"].get("trial") and
          approval(item).get("system") and provider_ready(item), "Module is not active")
  path = zerog_system.MODULE_API
  entry = next((f for f in item["files"] if f["path"] == path), None)
  require(entry and (folder / path).resolve() == folder / path and
          hashlib.sha256((folder / path).read_bytes()).hexdigest() == entry["sha256"], "Module handler changed or missing")

  def ready():
    return allowed() and not safe_mode(root)

  with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    (directory / "input").write_text(json.dumps(payload, allow_nan=False))
    env = {"PATH": os.environ["PATH"], "HOME": tmp, "PYTHONPATH": str(folder), "PYTHONNOUSERSITE": "1",
           "STARPILOT_ZEROG_SLOT": slot, "STARPILOT_ZEROG_RELEASE": str(compat.REPO), "OPENBLAS_NUM_THREADS": "1"}
    require(ready(), "Park and sign in to Galaxy")
    run_child([sys.executable, "-B", "-m", zerog_system.__name__, tmp], folder, env, ready, 10, private=True)
    output = directory / "output"
    require(ready() and stat.S_ISREG(output.lstat().st_mode) and output.stat().st_size <= 256 * 1024, "Module response unavailable")
    result = json.loads(output.read_bytes())
    require(type(result) is dict, "Invalid module response")
    json.dumps(result, allow_nan=False)
    return result


def preflight(platforms, dashcam, system=False, changed=(), model=None):
  import opendbc
  import openpilot.starpilot.car
  overlay = Path.cwd() / "openpilot/starpilot/car"
  if overlay.is_dir():
    openpilot.starpilot.car.__path__.insert(0, str(overlay))
  controllers = Path.cwd() / "openpilot/selfdrive"
  if controllers.is_dir() and not system:
    from importlib import import_module
    from openpilot.selfdrive import use_controller_paths
    use_controller_paths(Path.cwd())
    for path in sorted(controllers.rglob("*.py")):
      name = path.relative_to(Path.cwd()).as_posix()
      require(controller(name), "Unexpected controller file")
      module = import_module(name[:-3].replace("/", "."))
      require(Path(module.__file__).resolve() == path, "Wrong controller import")
      if "/lib/" not in name:
        require(callable(getattr(module, "main", None)), "Controller is missing its main function")
  if system:
    from openpilot.common.basedir import BASEDIR
    require(Path(BASEDIR).resolve() == Path.cwd(), "Wrong StarPilot runtime import")
    from openpilot.system.manager import manager
    require(Path(manager.__file__).resolve() == Path.cwd() / zerog_system.MANAGER and callable(manager.main), "Wrong manager import")
    zerog_system.check_processes(manager.managed_processes.values(), changed)
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.values import PLATFORMS
  from openpilot.starpilot.vehicle_selection import choices
  require(Path(opendbc.__file__).resolve().is_relative_to(Path.cwd() / DBC), "Wrong opendbc import")
  available = {c.platform for c in choices()}
  require(available and (platforms or system) and set(platforms) <= available, "The port did not register every vehicle")
  uses_model = False
  for name in platforms:
    interface = interfaces[name]
    cp = interface.get_non_essential_params(name)
    require(name in PLATFORMS and cp.carFingerprint == name and cp.dashcamOnly == dashcam, "Unexpected vehicle configuration")
    if model is not None:
      uses_model |= any(config.safetyModel.raw == model for config in cp.safetyConfigs)
    interface(cp)
  require(model is None or uses_model, "No declared vehicle selected the new safety mode")


def safety_dependencies(repo, head, work, allowed):
  # The cross-mode TX checks import the full release test catalog, including pytest fixtures.
  import tomllib
  from openpilot.starpilot.galaxy.zerog import download
  packages = tomllib.loads(git(repo, "show", head + ":uv.lock").decode())["package"]
  deadline = time.monotonic() + 45
  paths = []
  for name in ("pytest", "iniconfig", "pluggy", "packaging", "pygments"):
    wheels = [w for pkg in packages if pkg["name"] == name for w in pkg["wheels"]
              if w["url"].startswith("https://files.pythonhosted.org/packages/") and w["url"].endswith("-none-any.whl")]
    require(len(wheels) == 1 and 0 < wheels[0]["size"] <= 4 * 1024**2, "Missing locked Python test dependency")
    wheel = wheels[0]
    data = download(wheel["url"], wheel["size"], allowed, deadline)
    require("sha256:" + hashlib.sha256(data).hexdigest() == wheel["hash"], "Test dependency failed its integrity check")
    path = work / (name + ".whl")
    path.write_bytes(data)
    paths.append(str(path))
  return os.pathsep.join(paths)


def safety_tests(files, model=None):
  import unittest
  from opendbc.safety.tests.libsafety import libsafety_py
  require(Path(libsafety_py.__file__).resolve().is_relative_to(Path.cwd() / DBC), "Wrong safety test import")
  libsafety_py.load(libsafety_py._build_libsafety())
  tests = Path(DBC) / "safety/tests"
  if model is not None:
    safety = libsafety_py.libsafety
    require(safety.set_safety_hooks(model, 0) == 0 and not safety.get_controls_allowed(), "New safety mode must start disarmed")
    require(safety.set_safety_hooks(0, 0) == 0 and not safety.get_controls_allowed(), "Cannot restore silent mode")
  names = {"test_defaults"}
  for path in files:
    if path.startswith(DBC + "/safety/modes/"):
      stem = Path(path).stem
      matches = [f.stem for f in tests.glob("test_*.py") if stem == f.stem[5:] or stem.startswith(f.stem[5:] + "_")]
      require(matches, f"No release safety tests for {stem}")
      names.update(matches)
  for name in sorted(names, key=lambda n: (n != "test_defaults", n)):
    module = "opendbc.safety.tests." + name
    suite = unittest.defaultTestLoader.loadTestsFromName(module)
    result = unittest.TextTestRunner(failfast=True).run(suite)
    require(result.wasSuccessful() and result.testsRun > len(result.skipped), f"Native safety tests failed for {name}")


def build_panda(work, env, allowed, profile):
  # Keep the release images intact. A build check is never a flash authorization.
  target = "board/obj/" + profile + ".bin.signed"
  require(valid_profile(profile), "Unknown Panda profile")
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
  tree = reader("rev-parse", head + ":" + DBC).strip()
  if "port" in item:
    require(head == item["base"], "External port requires its exact StarPilot revision.")
  else:
    require(tree == rule["opendbc"], "Port base changed. Check for a compatible package.")
  images = rule.get("firmware", {})
  system = rule.get("system", False)
  rebuild = (rebuild and not system) or bool(images)
  require(not item.get("deleted") and item["size"] <= (MAX_SYSTEM_SOURCE if system else MAX_SOURCE), "Unsupported port size or deletions")
  ports = root / "ports"
  ports.mkdir(mode=0o700, exist_ok=True)
  require(not ports.is_symlink() and shutil.disk_usage(ports).free > 256 * 1024**2, "Free at least 256 MB before building")
  if system:
    require(shutil.disk_usage(ports).free > 6 * 1024**3, "Free at least 6 GB before building a system package")
  with tempfile.TemporaryDirectory(dir=ports) as tmp:
    work = Path(tmp)
    dest = work / "slot"
    dest.mkdir()
    trees = [DBC, "panda", "upstream-sync.json"] if rebuild else [DBC]
    trees.extend(f["path"] for f in item["files"] if controller(f["path"]))
    if any(f["path"].startswith("openpilot/starpilot/car/") for f in item["files"]):
      trees.append("openpilot/starpilot/car")
    if system:
      zerog_system.checkout(repo, head, dest, work)
    else:
      with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", head, "--", *trees))) as archive:
        archive.extractall(dest, filter="data")
    accepts = zerog_system.supported if system else supported
    mode = rule.get("safetyMode")
    model = None
    for entry in item["files"]:
      name = entry["path"]
      if name.startswith("pictures/"):
        continue
      require(accepts(name, bool(images)) and ("port" in item or name.startswith((DBC + "/car/", DBC + "/dbc/"))),
              "Unsupported native file")
      path = dest / name
      require(path.resolve() == dest.resolve() / name, "Port cannot replace or follow a link")
      require(not path.exists() or name in item["requires"], "Port must pin each file it replaces")
      if name in item["requires"]:
        require(path.is_file() and reader("rev-parse", head + ":" + name).strip() == item["requires"][name],
                "Port replacement base changed")
      raw = get(raw_url(item, f'modules/{item["id"]}/files/{name}'), entry["size"])
      require(len(raw) == entry["size"] and digest(raw) == entry["sha256"], "Port download failed its integrity check")
      validate_payload(name, raw)
      if name == registry.SCHEMA:
        model = registry.number(mode, path.read_bytes(), raw)
      if system and name in (BOARD_MAIN, zerog_system.MANAGER):
        zerog_system.check_replacement(name, path.read_bytes(), raw)
      elif name == BOARD_MAIN:
        check_board_startup(path.read_bytes(), raw)
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_bytes(raw)
    env = {"PATH": os.environ["PATH"], "HOME": tmp, "PYTHONPATH": os.pathsep.join(str(p) for p in (dest / "opendbc_repo", repo)),
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "OPENBLAS_NUM_THREADS": "1", "PARAMS_ROOT": str(work / "params")}
    if mode:
      registry.register(dest, mode, model)
    if system:
      env["PYTHONPATH"] = str(dest)
      env["STARPILOT_ZEROG_RELEASE"] = str(repo)
      zerog_system.build(dest, env, allowed, run_child)
    check = [sys.executable, "-B", "-m", __name__, "system" if system else "check", json.dumps(rule["platforms"]), json.dumps(rule["dashcam"])]
    if system:
      check.append(json.dumps([f["path"] for f in item["files"] if f["path"].endswith(".py")]))
      check.append(json.dumps(model))
    run_child(check, dest, env, allowed, 45)
    if rebuild:
      if images:
        deps = safety_dependencies(repo, head, work, allowed)
        run_child([sys.executable, "-B", "-m", __name__, "safety", json.dumps([f["path"] for f in item["files"]]), json.dumps(model)],
                  dest, dict(env, PYTHONPATH=deps + os.pathsep + env["PYTHONPATH"], SAFETY_UBSAN_TRAP="1", TMPDIR=tmp), allowed, 300)
      if profile is None:
        from openpilot.common.hardware import HARDWARE
        model = HARDWARE.get_device_type()
        require(model in ("tici", "tizi", "mici"), "Unsupported Panda hardware")
        profile = "panda_h7" if model != "tici" else "panda_paired" if Path("/data/starpilot-c3-paired").is_file() else "panda"
      env.update(GIT_DIR=reader("rev-parse", "--absolute-git-dir").strip(), GIT_WORK_TREE=str(dest), GIT_OPTIONAL_LOCKS="0")
      require(not images or profile in images, "The port lacks a build for this device")
      shutil.rmtree(dest / "panda/board/obj")
      built = {key: build_panda(dest, env, allowed, key) for key in sorted(images or [profile])}
      require(not images or built == images, "Panda build differs from the reviewed firmware. Previous install retained.")
      item["build"] = profile + " · " + built[profile]
      for key in images:
        name = key + ".bin.signed"
        (dest / "panda/board/obj" / name).rename(work / name)
      if system:
        shutil.rmtree(dest / "panda/board/obj")
      else:
        shutil.rmtree(dest / "panda")
      if images:
        (dest / "panda/board/obj").mkdir(parents=True)
        (dest / "openpilot/selfdrive/pandad").mkdir(parents=True, exist_ok=True)
        for key in images:
          name = key + ".bin.signed"
          (work / name).rename(dest / "panda/board/obj" / name)
      if not system:
        (dest / "upstream-sync.json").unlink()
    require(allowed() and reader("rev-parse", "HEAD").strip() == head, "StarPilot or parked state changed during installation")
    item["tree"] = tree
    item["slot"] = zerog_system.digest(dest) if system else tree_digest(dest)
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


def restore_layers(state):
  from openpilot.starpilot.galaxy.zerog import resolve
  broken = compat.relationship_issues(state["installed"])
  for item in state["installed"]:
    if (item["source"], item["id"]) in broken:
      item["enabled"] = False
  state["active"] = resolve(state["installed"])


def activate(root):
  """Called by the trusted launcher before manager or any port imports."""
  if safe_mode(root):
    return None
  state = read_state(root)
  # The launcher runs before manager applies any pending provider change.
  blocked = [i for i in state["installed"] if i["enabled"] and not i.get("slot") and not provider_ready(i)]
  if blocked:
    for package in blocked:
      package["enabled"] = False
    restore_layers(state)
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
    restore_layers(state)
    if good and not good["enabled"]:
      good = fallback = None
    restored = "the previous port" if good else "original StarPilot vehicle support"
    state["native"] = {"good": good, "message": f"{reason}. Restored {restored}."}
    write_state(root, state)
    return fallback


def confirm(root, slot, board_count=None):
  with compat.exclusive(ValueError):
    state = read_state(root)
    item = selected(state)
    if item and state.get("native", {}).get("trial") == slot == item["slot"]:
      if item.get("port", {}).get("firmware"):
        token = os.environ.get("STARPILOT_ZEROG_BOOT")
        require(token and board_count and json.loads((root / "firmware.json").read_bytes()) == [token, slot, board_count],
                "Not every Panda completed this startup")
      state["native"] = {"good": copy.deepcopy(item), "message": "Port started successfully."}
      write_state(root, state)


if __name__ == "__main__":
  if sys.argv[1] in ("check", "system"):
    system = sys.argv[1] == "system"
    preflight(json.loads(sys.argv[2]), json.loads(sys.argv[3]), system, json.loads(sys.argv[4]) if system else (), json.loads(sys.argv[5]) if system else None)
  elif sys.argv[1] == "safety":
    safety_tests(json.loads(sys.argv[2]), json.loads(sys.argv[3]) if len(sys.argv) > 3 else None)
  elif sys.argv[1] == "boot":
    with compat.exclusive(ValueError):
      token = start_attempt(ROOT)
      active = activate(ROOT)
      if token:
        item = selected(read_state(ROOT)) if active else None
        if item and item["slot"] == active.name:
          port = item.get("port", {})
          print(token, active.name, "panda" if port.get("firmware") else "release", "system" if port.get("system") else "overlay")
        else:
          print(token)
