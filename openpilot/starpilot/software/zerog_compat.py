"""Check a pinned target without importing or running anything from it."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from openpilot.starpilot.zerog import ROOT, read_state
from openpilot.starpilot.software import zerog_plan

API = "openpilot/starpilot/zerog_api.json"
BRAND = "openpilot/starpilot/ui/brand.py"
REPO = Path(os.environ.get("STARPILOT_ZEROG_RELEASE") or Path(__file__).resolve().parents[3])


class PackageConflict(ValueError):
  def __init__(self, items, reason, path):
    super().__init__(reason)
    self.items = items
    self.path = path


@contextmanager
def checking(*items, path=None):
  # Preserve the source and package IDs. Different modules can edit the same file.
  try:
    yield
  except ValueError as error:
    raise PackageConflict(items, str(error), path) from error


@contextmanager
def exclusive(error):
  # Galaxy and fast checkout run in separate processes in the installed tree.
  fd = os.open(REPO, os.O_RDONLY | os.O_DIRECTORY)
  try:
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      raise error("StarPilot or ZeroG is updating. Try again shortly.") from None
    yield
  finally:
    os.close(fd)


def identity(state):
  return hashlib.sha256(json.dumps(state["installed"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def blocked(root, state):
  try:
    report = json.loads((root / "blocked.json").read_bytes())
    return report if report["installed"] == identity(state) else None
  except (FileNotFoundError, ValueError, TypeError, KeyError):
    return None


def relationship_issues(installed, excluded=()):
  """Return unsatisfied packages, including dependents, within each source's own namespace."""
  if not any(p.get("depends") or p.get("conflicts") or p.get("port", {}).get("extension", {}).get("imports") for p in installed):
    return {}
  active = {(p["source"], p["id"]): p for p in installed if p["enabled"] and p["kind"] != "Source"}
  rejected = set(excluded)
  problems = {}
  visiting = set()
  checked = set()

  def check(key):
    if key in checked:
      return key not in problems
    if key in visiting:
      problems[key] = "Circular module dependency"
      return False
    visiting.add(key)
    item = active[key]
    for name, version in item.get("depends", {}).items():
      dep = (key[0], name)
      if dep not in active or dep in rejected or not zerog_plan.matches(active[dep]["version"], version) or not check(dep):
        problems.setdefault(key, f'Requires {name} {version} from the same source. Install and enable it first.')
        break
    for alias, pin in item.get("port", {}).get("extension", {}).get("imports", {}).items():
      from openpilot.starpilot.software.zerog_extensions import dependency, spec
      dep = dependency(pin["source"])
      provider = active.get(dep)
      if (not provider or dep in rejected or provider["version"] != pin["version"] or
          not set(pin["names"]) <= set(spec(provider).get("exports", [])) or not check(dep)):
        problems.setdefault(key, f'Requires {pin["source"]} {pin["version"]} for {alias}. Review and install that library first.')
        break
    for name in item.get("conflicts", []):
      other = (key[0], name)
      if other in active and other not in rejected:
        problems[key] = f"Conflicts with {name}. Disable one of these packages first."
        break
    visiting.remove(key)
    checked.add(key)
    return key not in problems

  for key in active.keys() - rejected:
    check(key)
  return problems


def rebuildable(item):
  port = item.get("port", {})
  return port.get("firmware") == {} and not port.get("safetyMode")


def built_for(item):
  return item.get("builtFor", item.get("base"))


def dependencies(item, git, target, *, native=None):
  required = dict(item.get("requires", {}))
  for path, pin in (native or {}).get("appendOnly", {}).items():
    required[path] = pin["onto"]
  if required:
    rows = git("ls-tree", "-z", target, "--", *required).split("\0")
    actual = {r.split("\t", 1)[1]: r.split()[2] for r in rows if r.startswith(("100644 blob ", "100755 blob "))}
    # Only regular files actually supplied by a rebuildable module can be three-way merged.
    mergeable = {f["path"] for f in item["files"]} if rebuildable(item) else set()
    changed = [p for p, sha in required.items() if actual.get(p) != sha and (p not in mergeable or p not in actual)]
    if changed:
      return "Required files changed or missing", changed
  if rebuildable(item) and not (item["port"].get("radar") or item["port"].get("hooks")):
    # A path without a replacement pin was an addition. Never turn it into a replacement.
    added = [f["path"] for f in item["files"] if f["path"] not in required and not f["path"].startswith(("pictures/", "extension/"))]
    if added:
      rows = git("ls-tree", "-z", target, "--", *added).split("\0")
      occupied = [r.split("\t", 1)[1] for r in rows if r]
      if occupied:
        return "New module files now exist in StarPilot", occupied
  if item["kind"] == "Source":
    if not re.fullmatch("[a-f0-9]{40}", item["base"]):
      raise ValueError("Missing source base")
    try:
      delta = set(git("diff", "--name-only", "--no-renames", "-z", item["base"], target, "--").split("\0")) - {""}
    except subprocess.CalledProcessError:
      return "Source base unavailable. Check the port against this release", []
    paths = {f["path"] for f in item["files"] if not f["path"].startswith("pictures/")} | set(item.get("deleted", []))
    from openpilot.starpilot.galaxy.zerog_source import compatibility
    status, changes = compatibility(paths, delta)
    if changes:
      return status, changes
  return "", []


def local_reader(repo):
  from openpilot.starpilot.galaxy.zerog_source import git as local_git

  def git(*args):
    return local_git(repo, *args, env=dict(os.environ, GIT_NO_LAZY_FETCH="1")).decode()
  return git


def check_revision(git, target, root=None):
  root = ROOT if root is None else root
  state = read_state(root)
  if not isinstance(state["installed"], list) or not isinstance(state["active"], dict) or any(
      not isinstance(i, dict) or type(i.get("enabled")) is not bool or not all(isinstance(i.get(k), str) for k in ("kind", "name", "id", "source"))
      for i in state["installed"]):
    raise ValueError("Cannot verify ZeroG state. Update stopped.")
  enabled = [i for i in state["installed"] if i["enabled"]]
  if state["active"] and not enabled:
    raise ValueError("Inconsistent ZeroG state. Update stopped.")
  if state.get("native", {}).get("trial"):
    raise ValueError("ZeroG: Wait for the new port's startup checks before updating.")
  if not enabled:
    return
  target = git("rev-parse", "--verify", target + "^{commit}").strip()
  if not re.fullmatch("[0-9a-f]{40}", target):
    raise ValueError("Cannot identify ZeroG update target")
  api = {}
  if git("ls-tree", target, "--", API).startswith("100644 blob "):
    api = json.loads(git("show", target + ":" + API))
    if type(api) is not dict or any(type(v) is not int for v in api.values()):
      raise ValueError("Invalid ZeroG compatibility data. Update stopped.")
  from openpilot.starpilot.galaxy import zerog_trust as trust
  from openpilot.starpilot.software import zerog_policy as policy
  conflicts = []
  target_version = zerog_plan.framework_version(api)
  for item in enabled:
    if zerog_plan.needs_update(item, target_version):
      reason, paths = f'This module needs ZeroG v{item["minZeroG"]} or later', []
    elif item.get("minZeroG") == 18 and api.get("Level", 0) < 18:
      reason, paths = "This module needs a newer ZeroG", []
    elif api.get(item["kind"]) != item.get("api", 1):
      reason, paths = "This release doesn't support this module format", []
    elif zerog_plan.advanced(item) and api.get("Studio") != 1:
      reason, paths = "This module needs a newer ZeroG runtime", []
    elif (item.get("depends") or item.get("conflicts")) and api.get("Relationships") != 1:
      reason, paths = "This release cannot check package dependencies", []
    elif item.get("port", {}).get("extension") and api.get("Extensions") != 1:
      reason, paths = "This release does not support ZeroG extensions", []
    elif zerog_plan.card_geometry(item) and api.get("RoadCardSize") != 1:
      reason, paths = "This release does not support custom road card sizes", []
    elif zerog_plan.shortcuts(item) and api.get("Shortcuts") != 1:
      reason, paths = "This release cannot deliver ZeroG shortcuts", []
    elif zerog_plan.drive_events(item) and api.get("DriveEvents") != 1:
      reason, paths = "This release cannot deliver the module’s driving events", []
    elif zerog_plan.workers(item) and api.get("Workers") != 1:
      reason, paths = "This release cannot supervise the module’s background workers", []
    elif zerog_plan.head_pose(item) and api.get("HeadPose") != 1:
      reason, paths = "This release cannot provide head position to display hooks", []
    elif item.get("starboard") and api.get("StarBoard") != 1:
      reason, paths = "This release does not support StarBoard layers", []
    elif (item.get("requiredProvider") or policy.isolated(item)) and item["kind"] != "Source" and api.get("RequiredProvider") != 1:
      reason, paths = "This release cannot enforce the module’s cloud provider requirement", []
    elif item.get("combined") and api.get("CombinedPorts") != 1:
      reason, paths = "This release cannot start a combined ZeroG build", []
    elif item["kind"] == "Port" and "port" in item:
      if item["port"].get("hooks") and api.get("Hooks" if item["port"]["hooks"] == 1 else "Hooks2") != 1:
        reason, paths = "This release does not support runtime hooks", []
      elif item["port"].get("radar") and api.get({1: "Radar", 2: "Radar2"}.get(item["port"]["radar"])) != 1:
        reason, paths = "This release does not support the radar plugin API", []
      elif item["port"].get("system") and api.get("System") != 1:
        reason, paths = "This release cannot boot a system package", []
      elif api.get("ExternalPort") != 1 or (target != built_for(item) and
            (not rebuildable(item) or api.get("SystemRebuild") != 1)):
        reason, paths = "External port needs a build for this StarPilot revision", []
      else:
        reason, paths = dependencies(item, git, target)
    elif item["kind"] == "Port":
      pin = None
      if git("ls-tree", target, "--", trust.LIST).startswith("100644 blob "):
        pin = trust.approval(item, json.loads(git("show", target + ":" + trust.LIST)))
      tree = git("rev-parse", target + ":opendbc_repo/opendbc").strip()
      if not pin or pin.get("native", {}).get("opendbc") != tree or tree != item.get("tree"):
        reason, paths = "This port needs a compatible build for the new release", ["opendbc_repo/opendbc"]
      else:
        reason, paths = dependencies(item, git, target, native=pin["native"])
    else:
      reason, paths = dependencies(item, git, target)
    if reason:
      conflicts.append({"source": item["source"], "id": item["id"], "name": item["name"], "reason": reason, "paths": paths[:6]})
  report_conflicts(git, target, root, state, conflicts)


def report_conflicts(git, target, root, state, conflicts):
  enabled = [i for i in state["installed"] if i["enabled"]]
  excluded = {(row["source"], row["id"]) for row in conflicts}
  affected = relationship_issues(enabled, excluded)
  for item in enabled:
    if reason := affected.get((item["source"], item["id"])):
      conflicts.append({"source": item["source"], "id": item["id"], "name": item["name"], "reason": reason, "paths": []})
  path = root / "blocked.json"
  if not conflicts:
    path.unlink(missing_ok=True)
    return
  version = target[:10]
  if git("ls-tree", target, "--", BRAND).startswith("100644 blob "):
    match = re.search(r"""^DISPLAY_VERSION = ["']([0-9]+\.[0-9]+\.[0-9]+)["']""", git("show", target + ":" + BRAND), re.MULTILINE)
    if match:
      version = match[1]
  report = {"installed": identity(state), "version": version, "target": target, "conflicts": conflicts}
  with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as tmp:
    try:
      json.dump(report, tmp)
      tmp.flush()
      os.fsync(tmp.fileno())
      os.replace(tmp.name, path)
    finally:
      Path(tmp.name).unlink(missing_ok=True)
  raise ValueError(f'ZeroG: {conflicts[0]["name"]} is incompatible with StarPilot {version}. Review and disable incompatible modules in ZeroG to continue.')


if __name__ == "__main__":
  reader = local_reader(sys.argv[1])
  check_revision(reader, "HEAD")
  from openpilot.starpilot.software.zerog_native import verify_update
  verify_update(ROOT, Path(sys.argv[1]), reader("rev-parse", "HEAD").strip())
