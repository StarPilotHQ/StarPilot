"""ZeroG extension contract. Pure validation, shared by the catalog, updater and SDK."""
import hashlib
import json
import re
import stat
from pathlib import Path

from openpilot.starpilot.software.zerog_plan import DRIVE_EVENTS as DRIVE_EVENTS, REF as REF, dependency as dependency, spec as spec

API = 1
DIRECTORY = ".zerog-extensions"
NAME = r"[a-z][a-z0-9_]{0,47}"
KEY = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
# Public names survive source moves. Each slot is checked against the target release before activation.
BINDINGS = {
  "model.action": "openpilot.selfdrive.modeld.modeld:get_action_from_model",
  "model.inference": "openpilot.selfdrive.modeld.modeld:ModelState.run",
  "starport.turn": "openpilot.starpilot.system.starport.nav_status:turn_message",
  "audio.load": "openpilot.selfdrive.ui.soundd:Soundd.load_sounds",
  "longitudinal.controller": "openpilot.selfdrive.controls.lib.longcontrol:LongControl.update",
  "lateral.controller": "openpilot.selfdrive.controls.lib.lateral_controller_factory:create_lateral_controller",
  "navigation.approach": "openpilot.starpilot.navigation.intent:approach_profile",
  "navigation.turn": "openpilot.starpilot.navigation.intent:turn_speed",
  "navigation.speed": "openpilot.starpilot.navigation.intent:cruise_ceiling",
  "planner.longitudinal": "openpilot.selfdrive.controls.lib.longitudinal_planner:LongitudinalPlanner.update",
  "starport.navigation": "openpilot.starpilot.system.starport.nav_status:parse_navigation",
  "starport.distance": "openpilot.starpilot.system.starport.nav_status:display_distance",
  "starport.maneuver": "openpilot.starpilot.system.starport.nav_status:maneuver_event",
  "home.render": "openpilot.starpilot.ui.home:HomeView.render",
  "home.press": "openpilot.starpilot.ui.home_state:HomeInput.press",
  "home.release": "openpilot.starpilot.ui.home_state:HomeInput.release",
  "home.cancel": "openpilot.starpilot.ui.home_state:HomeInput.cancel",
  "road.render": "openpilot.starpilot.ui.onroad:OnroadView.render",
}
# Only the selected projections are subscribed. No CAN/control publisher is exposed.
STREAMS = {
  "vehicle": ("carState", ("vEgo", "aEgo", "steeringAngleDeg", "steeringPressed", "brakePressed", "gasPressed", "standstill")),
  "location": ("gpsLocation", ("latitude", "longitude", "speed", "bearingDeg", "horizontalAccuracy", "hasFix")),
  "model": ("modelV2", ("frameId", "frameDropPerc", "modelExecutionTime")),
  "route": ("starpilotNavigation", ("navigation.enabled", "navigation.controlValid", "navigation.instruction.distanceMeters",
                                   "navigation.instruction.maneuverType", "navigation.instruction.maneuverModifier")),
  "externalgps": ("gpsLocationExternal", ("latitude", "longitude", "speed", "bearingDeg", "horizontalAccuracy", "hasFix")),
  "navigation": ("navInstruction", ("maneuverDistance", "maneuverType", "maneuverModifier", "distanceRemaining")),
  "radar": ("radarState", ("leadOne.present", "leadOne.dRel", "leadOne.vRel")),
  "sensors": ("accelerometer", ("acceleration.v",)),
  "rotation": ("gyroscope", ("gyroUncalibrated.v",)),
  "power": ("deviceState", ("started", "freeSpacePercent", "memoryUsagePercent")),
  "controls": ("selfdriveState", ("enabled", "active")),
}
AUDIO_EVENTS = ("engage", "disengage", "onroad", "offroad", "action", *DRIVE_EVENTS)
EVENTS = ("startup", "tick", *AUDIO_EVENTS, "can", "message", "shortcut", *STREAMS)
SURFACES = ("home", "road", "galaxy", "galaxy.home", "galaxy.navigation", "galaxy.models", "galaxy.system", "galaxy.starport")
ACCESS = ("storage", "network", "hardware", "audio", "driving", "python", "location", "vehicle", "navigation",
          "sensors", "actions", "display", "models", "can", "messages", "head_pose")
ROOT_KEYS = {"version", "access", "views", "service", "workers", "bindings", "imports", "exports", "models", "sounds", "style", "aliases"}


def driving_binding(target):
  """Permission disclosure for the resolved target, independent of the upload provider."""
  return BINDINGS.get(target, target).startswith((
    "opendbc.car.", "openpilot.selfdrive.car.", "openpilot.selfdrive.controls.", "openpilot.selfdrive.modeld.",
    "openpilot.starpilot.car.", "openpilot.starpilot.navigation.", "openpilot.starpilot.aol.", "openpilot.starpilot.flm.",
    "openpilot.starpilot.lateral.", "openpilot.starpilot.longitudinal.", "openpilot.starpilot.curve_speed.",
  ))


def require(ok, why):
  if not ok:
    raise ValueError("ZeroG extension · " + why)


def enabled(component, values):
  return "when" not in component or values.get(component["when"]) is True


def secret_file(root, item, key, *, legacy=False):
  scope = [item["source"], item["id"]]
  if legacy:
    scope.append(item["manifest"])
  return root / "private" / hashlib.sha256(json.dumps([*scope, key]).encode()).hexdigest()


def secret_files(root, item):
  """Map each declared private setting to its stable and legacy paths, in lookup order."""
  return {r["id"]: (secret_file(root, item, r["id"]), secret_file(root, item, r["id"], legacy=True))
          for r in item.get("settings", []) if r["type"] == "secret"}


def saved_secret(paths):
  # Services can start before Galaxy has migrated the currently installed manifest.
  if paths[0].parent.is_symlink():
    return None
  for path in paths:
    try:
      info = path.lstat()
    except FileNotFoundError:
      continue
    return path if stat.S_ISREG(info.st_mode) and info.st_size <= 4096 else None
  return None


def location(manifest):
  require(isinstance(manifest, str) and re.fullmatch("[a-f0-9]{64}", manifest), "Invalid module identity")
  return DIRECTORY + "/" + manifest


def records(values, limit, pattern, message):
  require(isinstance(values, list) and len(values) <= limit and all(isinstance(v, str) and re.fullmatch(pattern, v) for v in values)
          and len(set(values)) == len(values), message)


def validate(item, files):
  ext = spec(item)
  if type(ext) is dict and type(ext.get("version")) is int and ext["version"] > API:
    raise ValueError("This module needs a newer ZeroG extension API. Update StarPilot and try again.")
  require(type(ext) is dict and not ext.keys() - ROOT_KEYS and type(ext.get("version")) is int and ext["version"] == API,
          "Expected extension version 1 with supported fields")
  require(len(json.dumps(ext).encode()) <= 24576, "Keep extension metadata under 24 KiB")
  access = ext.get("access")
  records(access, len(ACCESS), NAME, "Invalid access list")
  require(set(access) <= set(ACCESS), "Unknown access declaration")
  needed = set()
  toggles = {s["id"] for s in item.get("settings", []) if s["type"] == "toggle"}
  for path in files:
    require(re.fullmatch(r"extension/(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_][a-zA-Z0-9_.-]*\.(py|json|csv|png|jpg|jpeg|wav|dbc|txt)", path),
            "Invalid extension file " + path)
    if path.endswith(".py"):
      needed.add("python")
  workers = ext.get("workers", {})
  require(type(workers) is dict and len(workers) <= 6 and ("workers" not in ext or workers), "Declare one to six workers")
  outputs = []
  for name, cfg in workers.items():
    require(re.fullmatch(NAME, name) and f"extension/worker_{name}.py" in files, "Supply extension/worker_NAME.py for each worker")
    require(type(cfg) is dict and cfg.keys() <= {"mode", "intervalMs", "when", "outputs"} and cfg.get("mode") in ("driving", "parked"),
            "Choose driving or parked for each worker")
    interval = cfg.get("intervalMs", 1000)
    require(type(interval) is int and 10 <= interval <= 60000, "Worker interval must be 10–60000 ms")
    require("when" not in cfg or cfg["when"] in toggles, "The worker switch must be a declared toggle")
    records(cfg.get("outputs", []), 8, NAME, "Invalid worker output")
    outputs.extend(cfg.get("outputs", []))
  records(outputs, 8, NAME, "Declare at most eight snapshots with one writer per name")
  if outputs:
    needed.add("storage")
  service = ext.get("service")
  if service is not None:
    require(type(service) is dict and not service.keys() - {"events", "period", "mode", "when", "can", "publish", "subscribe", "shortcuts"}
            and "extension/service.py" in files,
            "Supply extension/service.py and a service event list")
    events = service.get("events")
    records(events, len(EVENTS), NAME, "Declare service.events")
    require(events and set(events) <= set(EVENTS) and service.get("mode", "always") in ("always", "parked", "driving"), "Unknown event or mode")
    require("when" not in service or service["when"] in toggles, "The service switch must be a declared toggle")
    if "shortcuts" in service or "shortcut" in events:
      shortcuts = service.get("shortcuts")
      require("shortcut" in events and service.get("mode") != "parked" and type(shortcuts) is dict and 1 <= len(shortcuts) <= 8,
              "Declare 1 to 8 shortcuts and subscribe to shortcut in a driving or always service")
      require(all(re.fullmatch(NAME, key) and isinstance(label, str) and label.isprintable() and
                  label == label.strip() and 0 < len(label) <= 32 for key, label in shortcuts.items())
              and len(set(shortcuts.values())) == len(shortcuts), "Use unique shortcut IDs and short labels")
      needed.add("actions")
    filters = service.get("can", [])
    require(type(filters) is list and len(filters) <= 16 and bool(filters) == ("can" in events), "List the CAN bus and ID for each subscription")
    seen = set()
    for pair in filters:
      require(type(pair) is list and len(pair) == 2 and all(type(v) is int for v in pair) and 0 <= pair[0] < 128 and
              0 <= pair[1] <= 0x1fffffff and tuple(pair) not in seen, "Use unique [bus, address] receive filters")
      seen.add(tuple(pair))
    if filters:
      needed.add("can")
    records(service.get("publish", []), 8, NAME, "Invalid message names")
    records(service.get("subscribe", []), 8, r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}/" + NAME, "Use package/topic to subscribe")
    require(bool(service.get("subscribe")) == ("message" in events), "Subscribe to the message event and list package/topic pairs")
    if service.get("publish") or service.get("subscribe"):
      needed.add("messages")
    period = service.get("period", 5)
    require(type(period) is int and 1 <= period <= 86400, "Service period must be 1–86400 seconds")
    for event in events:
      if event in ("navigation", "route"):
        needed.add("navigation")
      elif event in ("externalgps", "location"):
        needed.add("location")
      elif event == "model":
        needed.add("models")
      elif event in ("sensors", "rotation"):
        needed.add("sensors")
      elif event in ("vehicle", "controls", "engage", "disengage", "radar") or event in DRIVE_EVENTS:
        needed.add("vehicle")
      elif event == "action":
        needed.add("actions")
  views = ext.get("views", [])
  require(type(views) is list and len(views) <= 16, "Use at most 16 views")
  ids = set()
  for view in views:
    require(type(view) is dict and not view.keys() - {"id", "surface", "title", "text", "key", "chart", "action", "open", "when", "accent",
                                                     "animation", "style", "position", "unit", "font", "image", "page", "shape", "size", "width", "height"},
            "Unsupported view field")
    require(re.fullmatch(NAME, view["id"]) and view["id"] not in ids and view["surface"] in SURFACES, "Invalid view ID or surface")
    ids.add(view["id"])
    geometry = view.keys() & {"shape", "size", "width", "height"}
    require(not geometry or view["surface"] == "road", "Only road cards have a size")
    if view["surface"] == "road":
      shape = view.get("shape", "rect")
      require(shape in ("round", "rect"), "Use round or rect for a road card")
      limits = {"size": (24, 240)} if shape == "round" else {"width": (64, 476), "height": (24, 240)}
      for field in geometry - {"shape"}:
        require(field in limits and type(view[field]) is int and limits[field][0] <= view[field] <= limits[field][1],
                "Use size for round cards (24–240), or width (64–476) and height (24–240) for rectangles")
      require(view.get("animation", "none") == "none", "Onroad cards must be static")
    require("when" not in view or view["when"] in toggles, "The view switch must be a declared toggle")
    require(re.fullmatch(r"#[a-fA-F0-9]{6}", view.get("accent", "#AB82FF")), "Use #RRGGBB for the accent")
    require(view.get("animation", "none") in ("none", "pulse", "orbit", "sweep") and view.get("font", "normal") in ("normal", "bold", "mono")
            and view.get("position", "left") in ("left", "right") and view.get("style", "card") in ("card", "compact", "hero"),
            "Unknown view style")
    for k in ("id", "key", "chart", "action", "open", "page"):
      require(k not in view or re.fullmatch(KEY, view[k]), "Invalid view field " + k)
    for k in ("title", "text", "unit"):
      require((k != "title" and k not in view) or (isinstance(view.get(k), str) and view[k].isprintable() and 0 < len(view[k]) <= 96),
              "Invalid view " + k)
    if "image" in view:
      require(view["surface"] == "home" and view["image"] in files and view["image"].endswith((".png", ".jpg", ".jpeg")), "Missing view image")
    if "action" in view:
      require(service and "action" in service["events"] and service.get("mode") != "driving" and view["surface"].startswith("galaxy"),
              "Actions need a Galaxy view and a parked action subscription")
    needed.add("display")
  for view in views:
    if "open" in view:
      other = next((v for v in views if v["id"] == view["open"]), None)
      require(other and other is not view and view["surface"] != "road" and
              (view["surface"] == "home" or other["surface"].startswith("galaxy")), "Link to another view on the same display")
  aliases = ext.get("aliases", {})
  bindings = ext.get("bindings", {})
  require(type(bindings) is dict and len(bindings) <= 64 and type(aliases) is dict and aliases.keys() <= bindings.keys(), "Invalid bindings or aliases")
  if "head_pose" in access:
    require("road.render" in bindings, "Head pose requires the road.render binding")
    needed.add("display")
  if bindings:
    from openpilot.starpilot.software import zerog_hooks
    require("extension/hooks.py" in files and not item["port"].get("hooks"), "Put extension bindings in extension/hooks.py")
    for key, handler in bindings.items():
      paths = aliases.get(key, [])
      records(paths, 4, r"[^ ]{1,240}", "Invalid migration aliases")
      require(key in BINDINGS or ":" in key, f"Unknown hook {key}. Check for a StarPilot update or ask the module author.")
      for path in [BINDINGS.get(key, key), *paths]:
        zerog_hooks.validate({"hooks": 2, "platforms": [], "dashcam": False, "firmware": {}, "targets": {path: handler}},
                             ["hooks.py"], item.get("settings", []))
        if driving_binding(path):
          needed.add("driving")
  exports = ext.get("exports", [])
  records(exports, 32, KEY, "Invalid library exports")
  if exports:
    require("extension/library.py" in files, "Supply extension/library.py for exports")
  imports = ext.get("imports", {})
  require(type(imports) is dict and len(imports) <= 16, "Invalid library imports")
  for alias, pin in imports.items():
    require(re.fullmatch(NAME, alias) and type(pin) is dict and set(pin) == {"source", "version", "names"} and
            re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", pin["version"]), "Pin the exact library version")
    dependency(pin["source"])
    records(pin["names"], 32, KEY, "Invalid library names")
    require(pin["names"], "Import at least one function")
    needed.add("python")
  if "models" in ext:
    from openpilot.starpilot.galaxy.zerog import MODEL_REPOSITORY
    require(MODEL_REPOSITORY.fullmatch(ext["models"]), "Invalid model repository")
    needed.add("models")
  if "style" in ext:
    from openpilot.starpilot.galaxy import starboard
    starboard.validate(ext["style"])
    needed.add("display")
  sounds = ext.get("sounds", {})
  require(type(sounds) is dict and sounds.keys() <= set(AUDIO_EVENTS), "Invalid audio event")
  for event, name in sounds.items():
    require(service and event in service["events"] and name in files and name.endswith(".wav"), "Missing audio file or event")
    needed.add("audio")
  require(not needed - set(access), "Declare access to " + ", ".join(sorted(needed - set(access))))
  require(service or workers or views or bindings or exports or "models" in ext or "style" in ext, "Empty extension")


def active(root, slot):
  from openpilot.starpilot.zerog import read_state
  if not re.fullmatch("[a-f0-9]{64}", slot):
    return []
  items = read_state(root)["installed"]
  return [i for i in items if i["enabled"] and i.get("slot") == slot and i.get("consent") == i.get("manifest") and spec(i)]


def resolve(item, source):
  """Resolve only declared names on the target release. Never guess by function similarity."""
  from openpilot.starpilot.software import zerog_hooks as hooks
  ext = spec(item)
  resolved = {}
  skipped = []
  for key, value in ext.get("bindings", {}).items():
    for name in (BINDINGS.get(key, key), *ext.get("aliases", {}).get(key, [])):
      path = hooks.source_path(name)
      attr, _, kind = name.split(":")[1].partition("@")
      try:
        hooks.definition(source(path), attr, name, kind)
      except (FileNotFoundError, hooks.MissingDefinition):
        continue
      require(name not in resolved, f"Duplicate binding {name}")
      resolved[name] = value
      break
    else:
      require(hooks.options(value).get("optional"), f"Missing required binding {key}. Check for a StarPilot update or ask the module author.")
      skipped.append(key)
  if skipped:
    require(resolved or ext.get("workers") or ext.get("service") or ext.get("views"), "All bindings unavailable")
  return resolved, skipped


def folder(root: Path, item):
  slot = item["slot"]
  require(re.fullmatch("[a-f0-9]{64}", slot), "Invalid build slot")
  return root / "ports" / slot / location(item["manifest"])


def check_component(name, code, ext):
  import ast
  names = {"service.py": ["handle"] if "service" in ext else [], "library.py": ext.get("exports", [])}
  names.update({f"worker_{key}.py": ["step"] for key in ext.get("workers", {})})
  for function in names.get(name, []):
    matches = [fn for fn in ast.parse(code).body if isinstance(fn, ast.FunctionDef) and fn.name == function]
    require(len(matches) == 1, f"Define {function} in extension/{name}")
    if function == "step" and name.startswith("worker_"):
      args = matches[0].args
      require(len(args.posonlyargs + args.args) == 1 and not args.kwonlyargs and not matches[0].decorator_list,
              "Use def step(context) in " + name)
    if name == "service.py":
      args = matches[0].args
      require(len(args.posonlyargs + args.args) == 3 and not args.kwonlyargs and not matches[0].decorator_list,
              "Use def handle(event, data, context) in extension/service.py")


def check(item, directory, source):
  from openpilot.starpilot.software import zerog_hooks
  ext = spec(item)
  bindings, skipped = resolve(item, source)
  for name in ("service.py", "library.py", "hooks.py", *(f"worker_{key}.py" for key in ext.get("workers", {}))):
    file = directory / name
    if file.exists():
      check_component(name, file.read_bytes(), ext)
  if ext.get("bindings"):
    code = (directory / "hooks.py").read_bytes()
    if bindings:
      zerog_hooks.check(bindings, code, source)
    for value in ext["bindings"].values():
      handler = zerog_hooks.options(value)["handler"]
      require(handler.isidentifier(), "Invalid handler")
  for view in ext.get("views", []):
    surfaces = {"home": ("home.render", "home.press", "home.release", "home.cancel"), "road": ("road.render",)}
    for ref in surfaces.get(view["surface"], ()):
      target = BINDINGS[ref]
      zerog_hooks.definition(source(zerog_hooks.source_path(target)), target.split(":")[1], target)
  return {"bindings": bindings, "skipped": skipped}


def stage(items, dest, source, env, run, allowed):
  import sys
  from openpilot.starpilot.software import zerog_compat
  path = dest / DIRECTORY
  path.mkdir(exist_ok=True)
  index = {}
  for item in items:
    key = item["manifest"]
    require(key not in index, "Two sources contain the same extension. Enable one copy.")
    directory = dest / location(key)
    directory.mkdir(exist_ok=True)
    with zerog_compat.checking(item):
      index[key] = check(item, directory, source)
  (path / "index.json").write_text(json.dumps(index, sort_keys=True))
  if any(spec(i).get("bindings") or any(v["surface"] in ("home", "road") for v in spec(i).get("views", [])) for i in items):
    (path / "hooks").touch()
  if any(spec(i).get("service") or spec(i).get("workers") for i in items):
    (path / "services").touch()
  # Preflight callbacks in a bounded disposable child only after local approval.
  if any("python" in spec(i)["access"] for i in items):
    metadata = dest.parent / "extensions.json"
    metadata.write_text(json.dumps(items))
    run([sys.executable, "-B", "-m", __name__, str(metadata), str(dest)], dest, env, allowed, 15, private=True)


def code_module(base, item, items, name):
  from types import ModuleType
  import sys
  manifest = item["manifest"]
  directory = base / location(manifest)
  filename = directory / (name + ".py")
  prefix = "zerog_ext_" + manifest
  if prefix not in sys.modules:
    package = ModuleType(prefix)
    package.__path__ = [str(directory)]
    sys.modules[prefix] = package
  module_name = prefix + "." + name
  if module_name in sys.modules:
    return sys.modules[module_name]
  code = filename.read_bytes()
  digest = next(f["sha256"] for f in item["files"] if f["path"] == "extension/" + filename.name)
  require(not filename.is_symlink() and hashlib.sha256(code).hexdigest() == digest, "Extension code changed")
  module = ModuleType(module_name)
  module.__file__ = str(filename)
  module.__package__ = prefix
  from openpilot.starpilot.software.zerog_plan import optional_versions
  module.settings = dict(item.get("settingValues", {}))
  module.optional = optional_versions(item, items)
  module.libraries = libraries(base, item, items)
  sys.modules[module_name] = module
  try:
    exec(compile(code, str(filename), "exec"), vars(module))
  except BaseException:
    sys.modules.pop(module_name, None)
    raise
  return module


def libraries(base, item, items):
  from types import SimpleNamespace
  result = {}
  for alias, pin in spec(item).get("imports", {}).items():
    key = dependency(pin["source"])
    dep = next((p for p in items if (p["source"], p["id"]) == key), None)
    require(dep and dep["version"] == pin["version"] and set(pin["names"]) <= set(spec(dep).get("exports", [])), "Missing library " + alias)
    lib = code_module(base, dep, items, "library")
    result[alias] = SimpleNamespace(**{name: getattr(lib, name) for name in pin["names"]})
  return SimpleNamespace(**result)


def road_card_id(item, view):
  # Follow the card across package updates. Titles and manifests can change.
  identity = json.dumps([item["source"], item["id"], view["id"]]).encode()
  return "zerog_" + hashlib.sha256(identity).hexdigest()[:24]


def register(base, state, hooks):
  import sys
  from openpilot.starpilot.software.zerog_hooks import options
  items = [i for i in state["installed"] if i["enabled"] and i.get("slot") == base.name and spec(i)]
  if not items:
    return
  plans = json.loads((base / DIRECTORY / "index.json").read_bytes())
  require(set(plans) == {p["manifest"] for p in items}, "Extension build changed")
  views = []
  for item in items:
    manifest = item["manifest"]
    require(item.get("consent") == manifest, "Missing local extension approval")
    settings = dict(item.get("settingValues", {}))
    for target, value in plans[manifest]["bindings"].items():
      opts = options(value)
      if not enabled(opts, settings):
        continue
      module, name = target.split(":")
      require(module not in sys.modules, "Binding imported too early · " + target)
      opts = dict(opts, extension=(base, item, items))
      hooks.setdefault(module, []).append((name, base / location(manifest), None, opts, settings, item["id"] + " " + target))
    for view in spec(item).get("views", []):
      if enabled(view, settings):
        if view["surface"] == "road":
          view = dict(view, layoutId=road_card_id(item, view))
        views.append((manifest, view))
  if any(v["surface"] in ("home", "road") for _, v in views):
    from openpilot.starpilot.software.zerog_views import Renderer
    renderer = Renderer(views)
    for key, callback in renderer.callbacks():
      module, name = BINDINGS[key].split(":")
      hooks.setdefault(module, []).append((name, None, None, {"callback": callback, "priority": 101}, {}, key))


if __name__ == "__main__":
  import inspect
  import sys
  from openpilot.starpilot.software.zerog_hooks import options
  modules = json.loads(Path(sys.argv[1]).read_bytes())
  root = Path(sys.argv[2])
  for module in modules:
    contract = spec(module)
    for name in contract.get("workers", {}):
      step = code_module(root, module, modules, "worker_" + name).step
      require(inspect.isfunction(step) and not inspect.iscoroutinefunction(step) and not inspect.isgeneratorfunction(step), "Use a synchronous worker step")
      inspect.signature(step).bind({})
    if contract.get("service"):
      inspect.signature(code_module(root, module, modules, "service").handle).bind("startup", {}, {})
    if contract.get("exports"):
      library = code_module(root, module, modules, "library")
      for symbol in contract["exports"]:
        require(callable(getattr(library, symbol)), "Invalid library export")
    if contract.get("bindings"):
      handlers = code_module(root, module, modules, "hooks")
      for binding, opt in contract["bindings"].items():
        fn = getattr(handlers, options(opt)["handler"])
        require(inspect.isfunction(fn) and inspect.iscoroutinefunction(fn) == binding.endswith("@async"), "Wrong binding handler")
