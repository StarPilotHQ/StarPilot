"""Pure package selection. Resolve only the exact sources the owner already added."""
import hashlib
import json
import re

VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?"
REQUIREMENT = rf"(?:{VERSION}|[\^~][0-9]+\.[0-9]+\.[0-9]+)"
FORMAT = 19
CATEGORIES = ("Themes", "Sounds", "Widgets", "Vehicle Specific", "Driving", "Models", "Navigation", "Hardware",
              "Connectivity", "Utilities", "System", "Developer Tools")
DRIVE_EVENTS = ("aol_engage", "aol_disengage", "longitudinal_engage", "longitudinal_disengage",
                "lead_departure", "green_light", "stop_confirmed", "slc_confirmed", "slc_confirmation_requested",
                "slc_detected", "lead_acquired", "lead_lost")
REF = r"(github|gitlab)[.]com/([A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*){1,5})@([A-Za-z0-9_][A-Za-z0-9_./-]*)#([A-Za-z0-9_][A-Za-z0-9_.-]*)"


def framework_version(api):
  # Earlier updaters require every entry in zerog_api.json to be an integer.
  parts = [api.get(key) for key in ("VersionMajor", "VersionMinor", "VersionPatch")]
  if all(type(n) is int and n >= 0 for n in parts):
    return ".".join(map(str, parts))
  return None


def needs_update(item, version):
  minimum = item.get("minZeroG")
  if not isinstance(minimum, str):
    return False
  return not version or tuple(map(int, version.split("."))) < tuple(map(int, minimum.split(".")))


def spec(item):
  return item.get("port", {}).get("extension", {})


def categories(item):
  """Infer labels for older listings and installs without changing the package or its permissions."""
  if item.get("categories"):
    return item["categories"]
  kind, port, ext = item["kind"], item.get("port", {}), spec(item)
  labels = []
  bindings = {name.partition(".")[0] for name in ext.get("bindings", {})}
  if item.get("vehicles") or kind == "Vehicle" or port.get("platforms") or (kind == "Port" and not port):
    labels.append("Vehicle Specific")
  if kind in ("Theme", "Bundle") or ext.get("style"):
    labels.append("Themes")
  if kind in ("Sound", "Bundle") or ext.get("sounds") or "audio" in bindings:
    labels.append("Sounds")
  if kind == "Models" or ext.get("models") or "model" in bindings:
    labels.append("Models")
  if port.get("radar"):
    labels.append("Hardware")
  if bindings & {"longitudinal", "lateral", "planner"} or "navigation.speed" in ext.get("bindings", {}):
    labels.append("Driving")
  if bindings & {"navigation", "starport"}:
    labels.append("Navigation")
  if ext.get("views") or bindings & {"home", "road"}:
    labels.append("Widgets")
  if "network" in ext.get("access", ()):
    labels.append("Connectivity")
  if ext.get("exports") or kind == "Source":
    labels.append("Developer Tools")
  if port.get("system"):
    labels.append("System")
  return labels[:3] or ["Utilities"]


def dependency(ref):
  match = re.fullmatch(REF, ref)
  if not match or len(ref) > 256:
    raise ValueError("ZeroG extension · Use host/owner/repo@branch#id for library imports")
  host, project, branch, module = match.groups()
  key = hashlib.sha256(json.dumps([host, project, branch], separators=(",", ":")).encode()).hexdigest()[:20]
  return key, module


def matches(version, requirement):
  if version == requirement:
    return True
  if not requirement.startswith(("^", "~")) or "-" in version:
    return False
  current = tuple(map(int, version.split(".")))
  minimum = tuple(map(int, requirement[1:].split(".")))
  # A caret keeps the first nonzero component fixed. Tilde allows patch updates.
  keep = 2 if requirement.startswith("~") else next((i + 1 for i, v in enumerate(minimum) if v), 3)
  return current >= minimum and current[:keep] == minimum[:keep]


def drive_events(item):
  return set(DRIVE_EVENTS).intersection(spec(item).get("service", {}).get("events", ()))


def card_geometry(item):
  return any(view.keys() & {"shape", "size", "width", "height"} for view in spec(item).get("views", []) if isinstance(view, dict))


def shortcuts(item):
  return spec(item).get("service", {}).get("shortcuts", {})


def workers(item):
  return item.get("port", {}).get("extension", {}).get("workers", {})


def head_pose(item):
  return "head_pose" in item.get("port", {}).get("extension", {}).get("access", [])


def advanced(item):
  service = item.get("port", {}).get("extension", {}).get("service", {})
  return (bool(item.get("optionalDepends")) or any(str(v).startswith(("^", "~")) for v in item.get("depends", {}).values())
          or any(row.get("type") in ("text", "secret") for row in item.get("settings", []))
          or bool({"can", "publish", "subscribe"} & service.keys()))


def requirements(item):
  for name, version in item.get("depends", {}).items():
    yield (item["source"], name), version, name
  for pin in spec(item).get("imports", {}).values():
    yield dependency(pin["source"]), pin["version"], pin["source"]


def select(sources, installed, requests):
  """Return dependency-first changes. Never add repositories or fetch files here."""
  if type(requests) is not list or not 1 <= len(requests) <= 64:
    raise ValueError("Select between 1 and 64 modules.")
  available = {(s["id"], p["id"]): dict(p, source=s["id"], commit=p.get("commit", s["commit"]))
               for s in sources for p in s["packages"]}
  current = {(p["source"], p["id"]): p for p in installed}
  roots = {}
  for row in requests:
    if type(row) is not dict or set(row) != {"source", "id"} or not all(type(v) is str for v in row.values()):
      raise ValueError("Invalid module selection")
    key = row["source"], row["id"]
    if key in roots or key not in available:
      raise ValueError("Duplicate or missing package. Refresh the source.")
    roots[key] = available[key]
  chosen, visiting, ordered = {}, set(), []

  def visit(key, path):
    if key in visiting:
      raise ValueError("Circular dependency · " + " → ".join([*path, key[1]]))
    if key in chosen:
      return
    if len(chosen) + len(visiting) >= 64:
      raise ValueError("Too many dependencies for one installation")
    pkg = available[key]
    if pkg["kind"] == "Source":
      raise ValueError(f'{pkg["name"]} only tracks compatibility.')
    visiting.add(key)
    for target, version, name in requirements(pkg):
      old = current.get(target)
      if target not in roots and old and old["enabled"] and old["kind"] != "Source" and matches(old["version"], version):
        continue
      dep = available.get(target)
      if not dep or not matches(dep["version"], version):
        raise ValueError(f'{pkg["name"]} needs {name} {version}. Add or refresh its source first.')
      visit(target, [*path, pkg["name"]])
    visiting.remove(key)
    chosen[key] = pkg
    old = current.get(key)
    if old and old.get("manifest") == pkg["manifest"] and old["enabled"]:
      return
    ordered.append(pkg)

  for key in roots:
    visit(key, [])
  if not ordered:
    raise ValueError("These modules are already installed and enabled.")
  return ordered


def validate_optional(item, slug):
  optional = item.get("optionalDepends", {})
  if (type(optional) is not dict or len(optional) > 16 or
      any(type(key) is not str or not re.fullmatch(slug, key) or key == item["id"] or
          type(value) is not str or not re.fullmatch(REQUIREMENT, value) or len(value) > 48 for key, value in optional.items())
      or optional.keys() & (item.get("depends", {}).keys() | set(item.get("conflicts", [])))):
    raise ValueError("Invalid optional module dependencies")
  return optional


def optional_versions(item, items):
  optional = item.get("optionalDepends", {})
  return {p["id"]: p["version"] for p in items if p.get("enabled") and p["source"] == item["source"] and
          p["id"] in optional and p.get("kind") != "Source" and matches(p["version"], optional[p["id"]])}
