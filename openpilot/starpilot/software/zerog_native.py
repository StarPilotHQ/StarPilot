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
from openpilot.starpilot.software import zerog_compat as compat, zerog_registry as registry, zerog_system, zerog_radar, zerog_hooks
from openpilot.starpilot.software import zerog_extensions as extensions, zerog_policy as policy
from openpilot.starpilot.zerog import MAX_STATE, ROOT, boot, read_state, safe_mode, sync_dir

DBC = "opendbc_repo/opendbc"
PROVIDER_MESSAGE = "Requires Konik. Select it in Data & Connections, then reboot while parked before enabling this module."
MAX_SOURCE = 8 * 1024 * 1024
MAX_SYSTEM_SOURCE = 32 * 1024 * 1024


class BuildUnavailable(ValueError):
  """A local build problem is not evidence that a package conflicts with a release."""


def require(condition, message):
  if not condition:
    raise ValueError(message)


def request_provider(item, revision, allowed):
  from openpilot.starpilot.connect import provider
  require(policy.isolated(item) and revision and allowed(), PROVIDER_MESSAGE)
  current = provider.status()
  require(current["revision"] == revision and not current["restartRequired"] and
          not (provider.root_path() / "switch.json").exists(), "Cloud selection changed. Restart or reload ZeroG.")
  provider.select_provider("konik", revision, allowed)


def provider_ready(item):
  required = policy.required(item)
  if not required:
    return True
  try:
    from openpilot.starpilot.connect import provider
    status = provider.configuration()
    return (required == status["active"] == status["selected"] == "konik" and
            not (provider.root_path() / "switch.json").exists())
  except (OSError, KeyError, TypeError, ValueError):
    return False


def members(item):
  return item.get("members", [item]) if item else []


def selection(items):
  if len(items) < 2:
    return items[0] if items else None
  ports = [i.get("port", {}) for i in items]
  return {"members": items, "name": " + ".join(i["name"] for i in items), "slot": items[0]["slot"],
          "platforms": sorted({p for i in items for p in i["platforms"]}),
          "build": next((i["build"] for i in items if i.get("build")), ""),
          "port": {"system": any(p.get("system") for p in ports),
                   "firmware": {k: v for p in ports for k, v in p.get("firmware", {}).items()}}}


def selected(state):
  return selection([i for i in state["installed"] if i.get("slot") and i["enabled"]])


def receipt(items):
  rows = [[p["source"], p["id"], p["manifest"]] for p in items]
  if any(p.get("builtFor") for p in items):
    return json.dumps([rows, [compat.built_for(p) for p in items]]).encode()
  return json.dumps(rows).encode()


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
  radar = type(rule) is dict and "radar" in rule
  hooks = type(rule) is dict and "hooks" in rule
  if type(rule) is dict and "extension" in rule:
    fields.add("extension")
  if hooks:
    fields.update(("hooks", "targets"))
    require(not system and not radar and not item.get("base") and not item.get("requires"),
            "A hook needs no release pin, replacements or firmware")
  if radar:
    fields.add("radar")
    require(not system and type(rule["radar"]) is int and rule["radar"] in (1, 2) and not rule.get("firmware") and
            not item.get("requires") and not item.get("base"), "Use Radar API 1 or 2 without release pins, replacements or firmware")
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
  require(not item.get("deleted"), "External ports cannot delete files")
  require(type(item.get("experimental")) is bool, "Experimental must be true or false")
  paths = [f["path"] for f in item["files"] if not f["path"].startswith("pictures/")]
  require(not any(policy.protected(path) for path in paths), policy.RESTRICTED)
  if "extension" in rule:
    extensions.validate(item, [p for p in paths if p.startswith("extension/")])
    paths = [p for p in paths if not p.startswith("extension/")]
    if not paths and not (hooks or radar or system):
      require(not platforms and not rule["dashcam"] and not images and not item.get("base") and not item.get("requires"),
              "A standalone extension requires no base or vehicle changes")
      return rule
  if hooks:
    zerog_hooks.validate(rule, paths, item.get("settings", []))
    return rule
  if radar:
    require(platforms and "radar.py" in paths and all(radar_file(p) for p in paths), "Supply radar.py and the supported platforms")
    return rule
  registry.validate(rule.get("safetyMode"), paths, item.get("requires", {}))
  if not platforms:
    require(system and not rule["dashcam"] and not images and all(zerog_system.device_library(p) or p.startswith((
      "openpilot/starpilot/ui/", "openpilot/starpilot/galaxy/", "openpilot/selfdrive/assets/", "openpilot/selfdrive/ui/",
      "openpilot/system/ui/")) for p in paths), "Provide a platform for vehicle, service or firmware changes")
  require(not any(p.endswith(".wav") and p in item.get("requires", {}) for p in paths), "Add a new sound instead of replacing a release alert")
  accepts = zerog_system.supported if system else supported
  require(paths and all(accepts(path, bool(images)) for path in paths), "Unsupported external port file or missing firmware receipt")
  # Library additions are checked against the exact target tree before extraction.
  require(all(p in item.get("requires", {}) for p in paths if p == BOARD_MAIN or (not system and controller(p) and "/lib/" not in p)),
          "Pin each shared controller and board startup file to the release")
  return rule


def radar_file(path):
  return path == "radar.py" or bool(re.fullmatch(r"radar/[a-zA-Z0-9_]+[.](py|dbc|json|csv|toml)", path))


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


def check_slot(root, item, *, repo=None, target=None):
  items = members(item)
  require(all(provider_ready(i) for i in items), PROVIDER_MESSAGE)
  rules = [approval(i) for i in items]
  slot = item["slot"]
  require(re.fullmatch("[a-f0-9]{64}", slot) and all(i["slot"] == slot for i in items), "Invalid port slot")
  folder = root / "ports" / slot
  checksum = zerog_system.digest if any(r.get("system") for r in rules) else tree_digest
  if not folder.is_dir() or folder.is_symlink() or checksum(folder) != slot:
    raise BuildUnavailable("Port files changed or are missing")
  marker = folder / ".zerog-modules"
  combined = len(items) > 1 or any(i.get("builtFor") for i in items)
  require((marker.read_bytes() if marker.exists() else None) == (receipt(items) if combined else None),
          "The installed modules do not match this build")
  reader = compat.local_reader(repo or compat.REPO)
  head = target or reader("rev-parse", "HEAD").strip()
  tree = reader("rev-parse", head + ":" + DBC).strip()
  for package, rule in zip(items, rules, strict=True):
    if "port" in package:
      require(head == compat.built_for(package) and (head == package["base"] or compat.rebuildable(package)),
              "StarPilot changed. Rebuild the port for this version.")
    require(rule.get("opendbc", tree) == package["tree"] == tree, "This port needs a rebuild for the installed StarPilot version")
  return folder


def run_child(args, cwd, env, allowed, timeout, *, private=False, diagnostics=None):
  with tempfile.TemporaryFile() as log:
    with subprocess.Popen(args, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True) as process:
      try:
        end = time.monotonic() + timeout
        while process.poll() is None:
          require(allowed(), "Build stopped. Check parked state and sign-in.")
          if time.monotonic() >= end:
            raise BuildUnavailable("Port build timed out. Retry while parked.")
          time.sleep(.2)
        if process.returncode:
          if private:
            raise ValueError("Module request failed")
          log.seek(max(0, log.tell() - 1024))
          detail = log.read().decode(errors="replace")
          print(detail, file=sys.stderr)
          # Only surface diagnostics the parent prepared for this build.
          if diagnostics and process.returncode == os.EX_DATAERR:
            key = detail.rstrip().rpartition("\n")[2]
            if key in diagnostics:
              raise diagnostics[key]
          raise ValueError("Port checks or Panda build failed. The previous install is unchanged.")
      finally:
        # Each check owns a session. Stop helpers left behind by an exited entry point.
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
  build = selected(state)
  good = state.get("native", {}).get("good") or {}
  path = zerog_system.MODULE_API
  owners = [i for i in members(build) if any(f["path"] == path for f in i["files"])]
  handlers = [i for i in owners if i["id"] == payload["id"]]
  require(len(handlers) == 1 and slot == build["slot"] == good.get("slot") and
          receipt(members(good)) == receipt(members(build)) and not state["native"].get("trial") and
          all(provider_ready(i) for i in members(build)) and approval(handlers[0]).get("system"), "Module is not active")
  item = handlers[0]
  entry = next((f for f in item["files"] if f["path"] == path), None)
  if len(owners) > 1:
    path = zerog_system.handler_path(item["manifest"])
  require(entry and (folder / path).resolve() == folder / path and
          hashlib.sha256((folder / path).read_bytes()).hexdigest() == entry["sha256"], "Module handler changed or missing")

  def ready():
    return allowed() and not safe_mode(root)

  with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    (directory / "input").write_text(json.dumps(payload, allow_nan=False))
    env = {"PATH": os.environ["PATH"], "HOME": tmp, "PYTHONPATH": str(folder), "PYTHONNOUSERSITE": "1",
           "STARPILOT_ZEROG_SLOT": slot, "STARPILOT_ZEROG_RELEASE": str(compat.REPO), "OPENBLAS_NUM_THREADS": "1"}
    if len(owners) > 1:
      env["STARPILOT_ZEROG_HANDLER"] = item["manifest"]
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


def safety_tests(files, model=None, *, full=False):
  import unittest
  from opendbc.safety.tests.libsafety import libsafety_py
  require(Path(libsafety_py.__file__).resolve().is_relative_to(Path.cwd() / DBC), "Wrong safety test import")
  libsafety_py.load(libsafety_py._build_libsafety())
  tests = Path(DBC) / "safety/tests"
  if model is not None:
    safety = libsafety_py.libsafety
    require(safety.set_safety_hooks(model, 0) == 0 and not safety.get_controls_allowed(), "New safety mode must start disarmed")
    require(safety.set_safety_hooks(0, 0) == 0 and not safety.get_controls_allowed(), "Cannot restore silent mode")
  if full:
    # Match the release unittest discovery roots. Keep the two native test catalogs separate.
    root = Path.cwd() / "opendbc_repo"
    for directory in (tests, Path(DBC) / "bluepilot_lateral/safety/tests"):
      require(any(directory.glob("test_*.py")), f"Missing native safety suite in {directory}")
      suite = unittest.TestLoader().discover(str(directory.resolve()), top_level_dir=str(root))
      result = unittest.TextTestRunner(failfast=True).run(suite)
      require(result.wasSuccessful() and result.testsRun > len(result.skipped), f"Native safety tests failed in {directory}")
    return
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


def source_bytes(root, item, entry, get, allowed, package_get=None, *, installed=None):
  # Only an exact copy of the reviewed input can repair the cache. Never reapply a merged file.
  from openpilot.starpilot.galaxy.zerog import digest, raw_url, save
  cache = root / "inputs"
  cache.mkdir(mode=0o700, exist_ok=True)
  sha = entry["sha256"]
  require(not cache.is_symlink() and re.fullmatch("[0-9a-f]{64}", sha), "Invalid module input")
  path = cache / sha
  require(not path.is_symlink() and allowed(), "Check ZeroG storage and stay parked.")
  for candidate in (path, installed):
    if candidate is None or not candidate.is_file() or candidate.stat().st_size != entry["size"]:
      continue
    if candidate != path and candidate.resolve() != candidate.absolute():
      continue
    raw = candidate.read_bytes()
    if len(raw) == entry["size"] and digest(raw) == sha:
      if candidate != path:
        save(path, raw, allowed)
      return raw
  if installed is not None:
    raise BuildUnavailable(f'Missing original files for {item["name"]}. Rebuild it in ZeroG before updating.')
  url = raw_url(item, f'modules/{item["id"]}/files/{entry["path"]}')
  raw = package_get(item, url, entry["size"]) if package_get else get(url, entry["size"])
  require(len(raw) == entry["size"] and digest(raw) == sha, "Port download failed its integrity check")
  save(path, raw, allowed)
  return raw


def release_source(root, repo, package, name, current, blob, get, allowed):
  # Remember the reviewed base independently of shallow updates and Git garbage collection.
  from openpilot.starpilot.galaxy.zerog import save, raw_url
  pin = package["requires"][name]
  require(re.fullmatch("[0-9a-f]{40}", pin) and allowed(), "Invalid base or parked state")
  path = root / "inputs" / ("base-" + pin)
  require(not path.is_symlink() and not path.parent.is_symlink(), "Invalid release source cache")
  if path.is_file() and path.stat().st_size <= MAX_SYSTEM_SOURCE:
    data = path.read_bytes()
    if git(repo, "hash-object", "--stdin", data=data).decode().strip() == pin:
      return data
  if pin == blob:
    data = current
  else:
    try:
      data = git(repo, "cat-file", "blob", pin, env=dict(os.environ, GIT_NO_LAZY_FETCH="1"))
    except subprocess.CalledProcessError:
      require(re.fullmatch("[0-9a-f]{40}", package["base"]), "Invalid StarPilot base")
      url = raw_url({"host": "github", "project": "StarPilotHQ/StarPilot", "commit": package["base"]}, name)
      data = get(url, MAX_SYSTEM_SOURCE)
  require(len(data) <= MAX_SYSTEM_SOURCE and git(repo, "hash-object", "--stdin", data=data).decode().strip() == pin,
          f"Cannot verify the original StarPilot file for {name}")
  save(path, data, allowed)
  return data


def merge_object(base, current, incoming, conflict):
  # Minified JSON often puts independent changes on a single line. Lists stay atomic.
  missing = object()
  result = {}
  for key in sorted(base.keys() | current.keys() | incoming.keys()):
    old, left, right = (obj.get(key, missing) for obj in (base, current, incoming))
    if all(isinstance(v, dict) for v in (old, left, right)):
      value = merge_object(old, left, right, conflict)
    else:
      a, b, c = (json.dumps(v, sort_keys=True) if v is not missing else None for v in (old, left, right))
      require(b == c or a == b or a == c, conflict)
      value = right if a == b else left
    if value is not missing:
      result[key] = value
  return result


def merge_file(repo, work, name, base, current, incoming, conflict):
  if current == incoming or incoming == base:
    return current
  if current == base:
    return incoming
  require(base is not None and not any(b"\0" in raw for raw in (base, current, incoming)), conflict)
  if name.endswith(".json"):
    values = [json.loads(raw) for raw in (base, current, incoming)]
    if all(isinstance(v, dict) for v in values):
      return json.dumps(merge_object(*values, conflict), ensure_ascii=False, allow_nan=False).encode()
  paths = [work / part for part in ("current", "base", "incoming")]
  for path, data in zip(paths, (current, base, incoming), strict=True):
    path.write_bytes(data)
  try:
    return git(repo, "merge-file", "-p", *[str(path.absolute()) for path in paths])
  except subprocess.CalledProcessError:
    raise ValueError(conflict) from None


def runtime_path(package, rule, name):
  if rule.get("extension") and name.startswith("extension/"):
    return extensions.location(package["manifest"]) + "/" + name.removeprefix("extension/")
  if rule.get("hooks"):
    return zerog_hooks.location(package["manifest"])
  if rule.get("radar"):
    return zerog_radar.location(package["manifest"]) + "/" + name
  return name


class _Build:
  """Resolve all contributions against one release, then publish a single verified slot."""

  def __init__(self, root, items, allowed, repo, target, rebuild):
    self.root = root
    self.ports = root / "ports"
    self.items = items
    self.allowed = allowed
    self.repo = repo
    self.target = target
    self.rules = [approval(i) for i in self.items]
    self.reader = compat.local_reader(self.repo)
    self.initial = self.reader("rev-parse", "HEAD").strip()
    self.head = self.target or self.initial
    self.tree = self.reader("rev-parse", self.head + ":" + DBC).strip()
    self.system = any(r.get("system") for r in self.rules)
    self.images = {}
    self.files = {}
    self.appends = {}
    self.platforms = {}
    self.hooks = [i for i in self.items if i.get("port", {}).get("hooks")]
    self.extended = [p for p in self.items if extensions.spec(p)]
    self.collect(rebuild)

  def collect(self, rebuild):
    modes = set()
    radars = set()
    for package, rule in zip(self.items, self.rules, strict=True):
      if "port" in package:
        if self.head != package["base"]:
          require(compat.rebuildable(package), "External port requires its exact StarPilot revision.")
          reason, paths = compat.dependencies(package, self.reader, self.head)
          require(not reason, f"{reason}. {' '.join(paths[:1])}")
          package["builtFor"] = self.head
        else:
          package.pop("builtFor", None)
      else:
        require(self.tree == rule["opendbc"], "Port base changed. Check for a compatible package.")
        self.appends[package["manifest"]] = rule.get("appendOnly", {})
      limit = MAX_SYSTEM_SOURCE if rule.get("system") else MAX_SOURCE
      require(not package.get("deleted") and package["size"] <= limit, "Unsupported port size or deletions")
      firmware = rule.get("firmware", {})
      for key, sha in firmware.items():
        require(self.images.get(key, sha) == sha, f"Conflicting Panda builds for {key}. Use a package with a reviewed combined build.")
        self.images[key] = sha
      if rule.get("safetyMode"):
        modes.add(rule["safetyMode"])
      if rule.get("radar"):
        require(radars.isdisjoint(rule["platforms"]), "Choose one radar decoder per vehicle")
        radars.update(rule["platforms"])
      for platform in rule["platforms"]:
        require(self.platforms.setdefault(platform, rule["dashcam"]) == rule["dashcam"], f"Conflicting Dashcam Mode for {platform}")
      accepts = zerog_system.supported if rule.get("system") else supported
      for entry in package["files"]:
        name = entry["path"]
        if not name.startswith("pictures/"):
          name = runtime_path(package, rule, name)
          if name == entry["path"]:
            require(accepts(name, bool(firmware)) and ("port" in package or name.startswith((DBC + "/car/", DBC + "/dbc/"))),
                    "Unsupported native file")
          self.files.setdefault(name, []).append((package, entry))
    require(all(provider_ready(i) for i in self.items), PROVIDER_MESSAGE)
    # Each local action belongs to its original module, even when handlers share a filename.
    handlers = self.files.pop(zerog_system.MODULE_API, [])
    require(len({i["id"] for i, _ in handlers}) == len(handlers), "Two Galaxy handlers use the same module ID")
    self.diagnostics = {}
    for package, entry in handlers:
      path = zerog_system.handler_path(package["manifest"]) if len(handlers) > 1 else zerog_system.MODULE_API
      self.files[path] = [(package, entry)]
      reason = f'{package["name"]} needs a synchronous handle(action, data) function in module_api.py.'
      self.diagnostics[path] = compat.PackageConflict([package], reason, zerog_system.MODULE_API)
    require(len(modes) <= 1, "Conflicting SafetyModel numbers. Register the modes in a combined release.")
    self.mode = next(iter(modes), None)
    self.rebuild = (rebuild and not self.system and not radars and not self.hooks and not self.extended) or bool(self.images)

  def check_storage(self):
    self.ports.mkdir(mode=0o700, exist_ok=True)
    if self.ports.is_symlink():
      raise BuildUnavailable("Check ZeroG storage before building.")
    free = shutil.disk_usage(self.ports).free
    if self.system and free <= 6 * 1024**3:
      raise BuildUnavailable("Free at least 6 GB before building a system package.")
    if free <= 256 * 1024**2:
      raise BuildUnavailable("Free at least 256 MB before building.")

  def checkout(self, dest, work):
    trees = [DBC, "panda", "upstream-sync.json"] if self.rebuild else [DBC]
    if not self.system:
      for name, contributions in self.files.items():
        if not controller(name):
          continue
        if all(name in pkg.get("requires", {}) for pkg, _ in contributions):
          trees.append(name)
        else:
          with compat.checking(*(pkg for pkg, _ in contributions), path=name):
            require(not self.reader("ls-tree", self.head, "--", name), "Port must pin each file it replaces")
    if any(name.startswith("openpilot/starpilot/car/") for name in self.files):
      trees.append("openpilot/starpilot/car")
    if self.system:
      zerog_system.checkout(self.repo, self.head, dest, work)
    else:
      with tarfile.open(fileobj=io.BytesIO(git(self.repo, "archive", self.head, "--", *trees))) as archive:
        archive.extractall(dest, filter="data")

  def merge(self, dest, work, get, package_get):
    model = None
    for name, contributions in self.files.items():
      path = dest / name
      require(path.resolve() == dest.resolve() / name, "Port cannot replace or follow a link")
      base = path.read_bytes() if path.is_file() else None
      original = self.reader("rev-parse", self.head + ":" + name).strip() if base is not None else None
      raw = base
      owners = []
      for package, entry in contributions:
        require(not path.exists() or name in package["requires"], "Port must pin each file it replaces")
        # Only a release pin may move an approved append to a different base.
        pin = self.appends.get(package["manifest"], {}).get(name)
        expected = pin["onto"] if pin else package["requires"].get(name)
        adapt = original and expected and compat.rebuildable(package)
        require(expected == original or (adapt and package["base"] != self.head), f"Port replacement base changed for {name}")
        installed = self.ports / package["slot"] / name if self.target else None
        data = source_bytes(self.root, package, entry, get, self.allowed, package_get, installed=installed)
        if adapt:
          published = release_source(self.root, self.repo, package, name, base, original, get, self.allowed)
          if expected != original:
            with compat.checking(package, path=name):
              data = merge_file(self.repo, work, name, published, base, data, f'Cannot merge {name} for {package["name"]} with StarPilot.')
        if pin:
          prefix = data[:pin["prefixBytes"]]
          require(git(self.repo, "hash-object", "--stdin", data=prefix).decode().strip() == package["requires"][name],
                  "Expected an append-only change")
          data = base + data[len(prefix):]
          require(hashlib.sha256(data).hexdigest() == pin["sha256"], "Unreviewed port merge")
        with compat.checking(package, path=entry["path"] if name in self.diagnostics else name):
          validate_payload(name, data)
          policy.review(name, base, data)
          if not policy.required(package) and policy.changes_limits(name, base, data):
            package["outputLimits"] = True
            require(provider_ready(package), PROVIDER_MESSAGE)
          if name == registry.SCHEMA:
            registry.number(package.get("port", {}).get("safetyMode"), base, data)
          if name == BOARD_MAIN and not package.get("port", {}).get("system"):
            check_board_startup(base, data)
        owners.append(package)
        if len(owners) == 1:
          raw = data
        else:
          names = " + ".join(owner["name"] for owner in owners)
          conflict = f"Cannot merge {name} for {names}. Disable one module or use compatible versions."
          with compat.checking(*owners, path=name):
            raw = merge_file(self.repo, work, name, base, raw, data, conflict)
      with compat.checking(*owners, path=name):
        if len(contributions) > 1:
          validate_payload(name, raw)
          policy.review(name, base, raw)
          if policy.firmware_source(name) and not any(policy.required(i) for i in owners) and policy.changes_limits(name, base, raw):
            for owner in owners:
              owner["outputLimits"] = True
            require(all(provider_ready(i) for i in owners), PROVIDER_MESSAGE)
        if name == registry.SCHEMA:
          model = registry.number(self.mode, base, raw)
        if self.system and name in (BOARD_MAIN, zerog_system.MANAGER):
          zerog_system.check_replacement(name, base, raw)
        elif name == BOARD_MAIN:
          check_board_startup(base, raw)
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_bytes(raw)
    return model

  def prepare_runtime(self, dest, work, model):
    release = self.repo
    if not self.system and self.head != self.initial:
      # Fast Update still has the previous checkout. Preflight against the target imports.
      release = work / "release"
      release.mkdir()
      zerog_system.checkout(self.repo, self.head, release, work)
    env = {"PATH": os.environ["PATH"], "HOME": str(work), "PYTHONPATH": os.pathsep.join(str(p) for p in (dest / "opendbc_repo", release)),
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "OPENBLAS_NUM_THREADS": "1", "PARAMS_ROOT": str(work / "params")}
    if self.mode:
      registry.register(dest, self.mode, model)
    if self.system:
      env["PYTHONPATH"] = str(dest)
      env["STARPILOT_ZEROG_RELEASE"] = str(self.repo)
      zerog_system.build(dest, env, self.allowed, run_child)
    return release, env

  def preflight(self, dest, release, env, model):
    if self.hooks or self.extended:
      def hook_source(path):
        target_path = dest / path
        if not self.system and not target_path.is_file():
          target_path = release / path
        return target_path.read_bytes()

      if self.extended:
        extensions.stage(self.extended, dest, hook_source, env, run_child, self.allowed)
      for package in self.hooks:
        code = dest / zerog_hooks.location(package["manifest"])
        with compat.checking(package):
          skipped = zerog_hooks.check(package["port"]["targets"], code.read_bytes(), hook_source)
        if skipped:
          package["skippedHooks"] = sorted(skipped)
        else:
          package.pop("skippedHooks", None)
        run_child([sys.executable, "-B", "-m", zerog_hooks.__name__, str(code), json.dumps(package["port"]["targets"])],
                  dest, env, self.allowed, 10)
      if self.hooks:
        (dest / zerog_hooks.DIRECTORY / "index.json").write_text(json.dumps([zerog_hooks.plan(i) for i in self.hooks], sort_keys=True))
    for package, rule in zip(self.items, self.rules, strict=True):
      if rule.get("radar"):
        directory = dest / zerog_radar.location(package["manifest"])
        for platform in rule["platforms"]:
          run_child([sys.executable, "-B", zerog_radar.__file__, str(directory), platform, json.dumps(package.get("settingValues", {})),
                     "check", str(rule["radar"])],
                    dest, env, self.allowed, 10)
    changed = json.dumps([name for name in self.files
                          if name.endswith(".py") and not name.startswith((".zerog-radar/", ".zerog-hooks/", ".zerog-extensions/"))])
    for dashcam in set(self.platforms.values()) or ({False} if self.system or not (self.hooks or self.extended) else set()):
      names = [p for p, value in self.platforms.items() if value == dashcam]
      check = [sys.executable, "-B", "-m", __name__, "system" if self.system else "check", json.dumps(names), json.dumps(dashcam)]
      if self.system:
        expected = model if any(r.get("safetyMode") and r["dashcam"] == dashcam for r in self.rules) else None
        check.extend([changed, json.dumps(expected)])
      run_child(check, dest, env, self.allowed, 45, diagnostics=self.diagnostics)

  def firmware(self, dest, work, env, model, profile):
    if self.images:
      deps = safety_dependencies(self.repo, self.head, work, self.allowed)
      run_child([sys.executable, "-B", "-m", __name__, "safety", json.dumps(list(self.files)), json.dumps(model)],
                dest, dict(env, PYTHONPATH=deps + os.pathsep + env["PYTHONPATH"], SAFETY_UBSAN_TRAP="1", TMPDIR=str(work)), self.allowed, 300)
    if profile is None:
      from openpilot.common.hardware import HARDWARE
      device = HARDWARE.get_device_type()
      require(device in ("tici", "tizi", "mici"), "Unsupported Panda hardware")
      profile = "panda_h7" if device != "tici" else "panda_paired" if Path("/data/starpilot-c3-paired").is_file() else "panda"
    env.update(GIT_DIR=self.reader("rev-parse", "--absolute-git-dir").strip(), GIT_WORK_TREE=str(dest), GIT_OPTIONAL_LOCKS="0")
    require(all(not r.get("firmware") or profile in r["firmware"] for r in self.rules), "The port lacks a build for this device")
    shutil.rmtree(dest / "panda/board/obj")
    built = {key: build_panda(dest, env, self.allowed, key) for key in sorted(self.images or [profile])}
    require(not self.images or built == self.images, "Panda build differs from the reviewed firmware. Previous install retained.")
    for package in self.items:
      package["build"] = profile + " · " + built[profile]
    for key in self.images:
      name = key + ".bin.signed"
      (dest / "panda/board/obj" / name).rename(work / name)
    if self.system:
      shutil.rmtree(dest / "panda/board/obj")
    else:
      shutil.rmtree(dest / "panda")
    if self.images:
      (dest / "panda/board/obj").mkdir(parents=True)
      (dest / "openpilot/selfdrive/pandad").mkdir(parents=True, exist_ok=True)
      for key in self.images:
        name = key + ".bin.signed"
        (work / name).rename(dest / "panda/board/obj" / name)
    if not self.system:
      (dest / "upstream-sync.json").unlink()

  def publish(self, dest, work):
    require(self.allowed() and self.reader("rev-parse", "HEAD").strip() == self.initial, "StarPilot or parked state changed during installation")
    if len(self.items) > 1 or any(i.get("builtFor") for i in self.items):
      (dest / ".zerog-modules").write_bytes(receipt(self.items))
    slot = zerog_system.digest(dest) if self.system else tree_digest(dest)
    for package, rule in zip(self.items, self.rules, strict=True):
      package.update(tree=self.tree, slot=slot, platforms=[] if rule.get("radar") else rule["platforms"])
      if len(self.items) > 1:
        package["combined"] = True
      else:
        package.pop("combined", None)
      if not self.rebuild:
        package.pop("build", None)
    if self.files:
      sync_dir(self.root / "inputs")
    path = self.ports / slot
    if path.exists():
      try:
        check_slot(self.root, selection(self.items), repo=self.repo, target=self.head)
        return
      except BuildUnavailable:
        # A damaged pending build can hash to the same destination on every retry.
        if not self.target or not self.allowed() or not disposable_build(self.root, self.target, slot):
          raise
        os.replace(path, work / "damaged")
    os.replace(dest, path)
    sync_dir(self.ports)


def stage(root, item, get, allowed, *, rebuild=False, profile=None, others=(), repo=None, target=None, package_get=None):
  build = _Build(root, [item, *others], allowed, repo or compat.REPO, target, rebuild)
  build.check_storage()
  with tempfile.TemporaryDirectory(dir=build.ports) as tmp:
    work = Path(tmp)
    dest = work / "slot"
    dest.mkdir()
    build.checkout(dest, work)
    model = build.merge(dest, work, get, package_get)
    release, env = build.prepare_runtime(dest, work, model)
    build.preflight(dest, release, env, model)
    if build.rebuild:
      build.firmware(dest, work, env, model, profile)
    build.publish(dest, work)


def disposable_build(root, target, slot):
  state = read_state(root)
  meta = state.get("native", {})
  pending = meta.get("prepared", {})
  path = root / "ports" / slot
  return (pending.get("target") == target and pending.get("slot") == slot and path.is_dir() and not path.is_symlink()
          and slot not in (os.getenv("STARPILOT_ZEROG_SLOT"), meta.get("trial"), (meta.get("good") or {}).get("slot"))
          and all(item.get("slot") != slot for item in state["installed"]))


def needs_update(state, target):
  return any(i["enabled"] and compat.rebuildable(i) and compat.built_for(i) != target for i in state["installed"])


def prepared_items(state, target):
  # Bind the staged slot to this exact set of approved modules. Settings stay on the live items.
  current = selected(state)
  prepared = state.get("native", {}).get("prepared", {})
  require(current and prepared.get("target") == target and prepared.get("previous") == current["slot"],
          "ZeroG: Rebuild for this update before switching StarPilot versions.")
  items = copy.deepcopy(members(current))
  for package in items:
    package.update(slot=prepared["slot"], tree=prepared["tree"])
    if package["manifest"] in prepared.get("outputLimits", ()):
      package["outputLimits"] = True
    if skipped := prepared.get("skippedHooks", {}).get(package["manifest"]):
      package["skippedHooks"] = skipped
    else:
      package.pop("skippedHooks", None)
    package.pop("build", None)
    if compat.rebuildable(package):
      if package["base"] != target:
        package["builtFor"] = target
      else:
        package.pop("builtFor", None)
  return items


def verify_update(root, repo, target):
  state = read_state(root)
  if needs_update(state, target):
    check_slot(root, selection(prepared_items(state, target)), repo=repo, target=target)


def prepare_update(repo, target, parked, progress, *, root=ROOT):
  """Called under the update lock only after the target is validated and fully downloaded."""
  state = read_state(root)
  if not needs_update(state, target):
    return
  reader = compat.local_reader(repo)
  compat.check_revision(reader, target, root)
  require(parked(), "ZeroG: Park before rebuilding System modules.")
  current = selected(state)
  require(current and not summary(state)["pending"], "ZeroG: Restart and confirm your installed modules first.")
  check_slot(root, current)
  meta = state["native"]
  if meta.get("prepared", {}).get("target") == target:
    try:
      verify_update(root, repo, target)
      return
    except (ValueError, KeyError, OSError):
      pass
  progress("Building ZeroG modules for the new release. Keep the device powered and parked.")
  items = copy.deepcopy(members(current))

  def offline(*args):
    raise BuildUnavailable("Missing original files. Rebuild the module in ZeroG before updating.")

  try:
    stage(root, items[0], offline, parked, others=items[1:], repo=repo, target=target)
  except (ValueError, OSError, subprocess.SubprocessError) as error:
    if not parked():
      raise ValueError("ZeroG: Build interrupted. Park and retry the update.") from error
    if isinstance(error, BuildUnavailable):
      raise ValueError(f"ZeroG: {error}") from error
    if not isinstance(error, ValueError):
      raise ValueError("ZeroG: Couldn't prepare the update. Check storage and retry while parked.") from error
    affected, paths = items, []
    if isinstance(error, compat.PackageConflict):
      affected = error.items
      if error.path:
        paths = [error.path]
    conflicts = [{"source": i["source"], "id": i["id"], "name": i["name"], "reason": str(error)[:240], "paths": paths}
                 for i in affected]
    compat.report_conflicts(reader, target, root, state, conflicts)
    raise
  require(parked() and state == read_state(root), "ZeroG: Module settings or parked state changed. Retry the update.")
  meta["prepared"] = {"slot": items[0]["slot"], "previous": current["slot"], "tree": items[0]["tree"], "target": target}
  meta["prepared"]["outputLimits"] = [i["manifest"] for i in items if i.get("outputLimits")]
  if skipped := {i["manifest"]: i["skippedHooks"] for i in items if i.get("skippedHooks")}:
    meta["prepared"]["skippedHooks"] = skipped
  require(prepared_items(state, target) == items, "ZeroG: Inconsistent module build. Update stopped.")
  check_slot(root, selection(items), repo=repo, target=target)
  from openpilot.starpilot.galaxy.zerog import encode
  for future in (dict(meta, trial=items[0]["slot"]), {"good": selection(items)}):
    require(len(encode(dict(state, native=future))) + 1024 <= MAX_STATE, "ZeroG: Storage limit reached. Update stopped.")
  require(parked(), "ZeroG: Park and retry the update.")
  write_state(root, state)


def write_state(root, state):
  from openpilot.starpilot.galaxy.zerog import save, encode
  raw = encode(state)
  require(len(raw) <= MAX_STATE, "ZeroG storage limit reached")
  save(root / "state.json", raw, lambda: True)
  sync_dir(root)


def restore_layers(state):
  from openpilot.starpilot.galaxy.zerog import resolve
  broken = compat.relationship_issues(state["installed"])
  for item in state["installed"]:
    if (item["source"], item["id"]) in broken:
      item["enabled"] = False
  state["active"] = resolve(state["installed"])


def check_legacy_limits(item, slot):
  # An older updater built this verified slot before controller edits were
  # inspected individually. Check once on the handoff to the new release.
  for package in members(item):
    rule = package.get("port")
    if not rule or policy.required(package):
      continue
    for entry in package["files"]:
      name = runtime_path(package, rule, entry["path"])
      if not (policy.firmware_source(name) or (name.endswith(".py") and name.startswith(policy.LIMIT_PATHS))):
        continue
      original = compat.REPO / name
      staged = slot / name
      if name == BOARD_MAIN and not staged.is_file():
        # A non-system slot keeps only the board image. Verify its cached source.
        proposed = source_bytes(slot.parent.parent, package, entry, None, lambda: True, None, installed=staged)
      else:
        proposed = staged.read_bytes()
      if policy.changes_limits(name, original.read_bytes() if original.is_file() else None, proposed):
        package["outputLimits"] = True
        require(provider_ready(package), PROVIDER_MESSAGE)
        break


def activate(root):
  """Called by the trusted launcher before manager or any port imports."""
  if safe_mode(root):
    return None
  state = read_state(root)
  if any(i.get("requiredProvider") and i.get("port") for i in state["installed"]):
    from openpilot.starpilot.galaxy.zerog import refresh_installed_providers
    if refresh_installed_providers(root, state):
      write_state(root, state)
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
    legacy_update = False
    if meta.get("prepared"):
      target = compat.local_reader(compat.REPO)("rev-parse", "HEAD").strip()
      if needs_update(state, target):
        replacements = prepared_items(state, target)
        for old, new in zip(members(item), replacements, strict=True):
          state["installed"][state["installed"].index(old)] = new
        item = selected(state)
        legacy_update = "outputLimits" not in meta.pop("prepared")
    slot = check_slot(root, item)
    if legacy_update:
      check_legacy_limits(item, slot)
    if not good or item["slot"] != good["slot"]:
      meta.update(trial=item["slot"], message="Checking the new ZeroG build on this start.")
      write_state(root, state)
    return slot
  except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
    reason = str(error)[:160]
    fallback = None
    # Roll back every previous member together. Never re-enable a package the user removed.
    current = {(p["source"], p["id"]): p for p in members(item)}
    previous = {(p["source"], p["id"]): p for p in members(good)}
    if good and previous.keys() <= current.keys():
      try:
        fallback = check_slot(root, good)
      except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        pass
    for key, package in current.items():
      if fallback and key in previous:
        state["installed"][state["installed"].index(package)] = previous[key]
      else:
        package["enabled"] = False
    restore_layers(state)
    if not fallback or not all(p["enabled"] for p in previous.values()):
      good = fallback = None
      for package in state["installed"]:
        if package.get("slot"):
          package["enabled"] = False
      restore_layers(state)
    restored = "the previous build" if good else "original StarPilot vehicle support"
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
      state["native"] = {"good": copy.deepcopy(item), "message": "ZeroG build started successfully."}
      write_state(root, state)


if __name__ == "__main__":
  if sys.argv[1] in ("check", "system"):
    system = sys.argv[1] == "system"
    try:
      preflight(json.loads(sys.argv[2]), json.loads(sys.argv[3]), system,
                json.loads(sys.argv[4]) if system else (), json.loads(sys.argv[5]) if system else None)
    except zerog_system.InvalidHandler as error:
      sys.stdout.flush()
      print(error, error.path, sep="\n", file=sys.stderr)
      sys.exit(os.EX_DATAERR)
  elif sys.argv[1] == "safety-all":
    safety_tests([], full=True)
  elif sys.argv[1] == "safety":
    safety_tests(json.loads(sys.argv[2]), json.loads(sys.argv[3]) if len(sys.argv) > 3 else None)
  elif sys.argv[1] == "boot":
    if selection_line := boot(ROOT):
      print(selection_line)
