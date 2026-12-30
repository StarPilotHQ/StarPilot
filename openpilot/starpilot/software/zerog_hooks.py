"""ZeroG runtime hooks. Attach wrappers only to declared Python definitions in the verified boot slot."""
import ast
from functools import cache, wraps
import hashlib
from importlib.machinery import PathFinder, SourceFileLoader
from types import ModuleType
import inspect
import json
import logging
from pathlib import Path
import re
import sys

from openpilot.starpilot.zerog import ROOT, read_state

DIRECTORY = ".zerog-hooks"
IDENT = r"[A-Za-z_][A-Za-z_0-9]*"
TARGET = re.compile(rf"((?:openpilot|opendbc[.]car)(?:[.]{IDENT})+):({IDENT}(?:[.]{IDENT})*)(?:@(get|set|async))?")
LOG = logging.getLogger("zerog.hooks")


def source_path(target):
  from openpilot.starpilot.software import zerog_system, zerog_policy
  match = TARGET.fullmatch(target)
  if not match or len(target) > 240 or "__" in target:
    raise ValueError(f"Invalid hook target {target}. Use module:Class.method or module:function")
  path = ("opendbc_repo/" if target.startswith("opendbc.") else "") + match[1].replace(".", "/") + ".py"
  if (zerog_policy.RESERVED.search(target.encode()) or not zerog_system.supported(path, False) or
      path.startswith(("openpilot/system/manager/", "openpilot/starpilot/drive_state/",
      "openpilot/starpilot/galaxy/module_api", "openpilot/starpilot/connect/", "openpilot/system/athena/"))):
    raise ValueError(f"Protected hook target {target}")
  return path


def options(value):
  return {"handler": value} if isinstance(value, str) else value


def validate(rule, paths, settings=()):
  targets = rule["targets"]
  version = rule["hooks"]
  if (type(version) is not int or version not in (1, 2) or rule["platforms"] or rule["dashcam"] or rule["firmware"] or
      paths != ["hooks.py"] or type(targets) is not dict or not 1 <= len(targets) <= 64):
    raise ValueError("Hooks require hooks.py, 1–64 targets and no vehicle or firmware changes")
  toggles = {s["id"] for s in settings if s["type"] == "toggle"}
  for target, value in targets.items():
    opts = options(value)
    if (type(target) is not str or type(opts) is not dict or opts.keys() - {"handler", "priority", "optional", "when"} or
        type(opts.get("handler")) is not str or len(opts["handler"]) > 80 or not re.fullmatch(IDENT, opts["handler"]) or
        type(opts.get("priority", 0)) is not int or abs(opts.get("priority", 0)) > 100 or type(opts.get("optional", False)) is not bool or
        ("when" in opts and (type(opts["when"]) is not str or opts["when"] not in toggles)) or
        (version == 1 and (type(value) is not str or "@" in target))):
      raise ValueError("Invalid hook declaration")
    source_path(target)


class MissingDefinition(ValueError):
  pass


def definition(raw, name, label, kind=""):
  try:
    node = ast.parse(raw)
    parts = name.split(".")
    for index, part in enumerate(parts):
      matches = [n for n in node.body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == part]
      if not matches:
        raise MissingDefinition(f"Missing or unsupported Python definition for {label}")
      if index == len(parts) - 1 and kind in ("get", "set"):
        if not isinstance(node, ast.ClassDef):
          raise ValueError
        decorator = "property" if kind == "get" else part + ".setter"
        matches = [n for n in matches if [ast.unparse(d) for d in n.decorator_list] == [decorator]]
      if len(matches) != 1 or (index != len(parts) - 1 and not isinstance(matches[0], ast.ClassDef)):
        raise ValueError
      node = matches[0]
    if (not isinstance(node, ast.AsyncFunctionDef if kind == "async" else ast.FunctionDef) or
        (kind not in ("get", "set") and any(not isinstance(d, ast.Name) or d.id not in ("staticmethod", "classmethod") for d in node.decorator_list)) or
        any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(node))):
      raise ValueError
    return node
  except MissingDefinition:
    raise
  except (ValueError, SyntaxError, RecursionError) as exc:
    raise ValueError(f"Missing or unsupported Python definition for {label}") from exc


def check(targets, code, source):
  # Catalog and update checks never import the target or execute a downloaded handler.
  skipped = []
  for target, value in targets.items():
    opts = options(value)
    handler = opts["handler"]
    path = source_path(target)
    name, _, kind = target.split(":")[1].partition("@")
    callback = definition(code, handler, handler, "async" if kind == "async" else "")
    args = callback.args
    if (callback.decorator_list or len(args.posonlyargs + args.args) != 2 or not args.vararg or not args.kwarg or args.kwonlyargs):
      raise ValueError(f"Use def {handler}(next_call, settings, *args, **kwargs) in hooks.py")
    try:
      definition(source(path), name, target, kind)
    except (FileNotFoundError, MissingDefinition) as exc:
      if not opts.get("optional"):
        raise ValueError(f"Missing or unsupported hook target {target}") from exc
      skipped.append(target)
    except OSError as exc:
      raise ValueError(f"Could not read hook target {target}") from exc
  if len(skipped) == len(targets):
    raise ValueError("None of this module’s hook targets exist on this release")
  return skipped


def wrap(original, callback, settings, label):
  enabled = True

  @wraps(original)
  def invoke(*args, **kwargs):
    nonlocal enabled
    if not enabled:
      return original(*args, **kwargs)
    called = False
    result = failure = None

    def next_call(*a, **kw):
      nonlocal called, result, failure
      if called:
        raise ValueError("A hook can call the next function only once")
      called = True
      try:
        result = original(*a, **kw)
        return result
      except BaseException as error:
        failure = error
        raise

    try:
      value = callback(next_call, settings, *args, **kwargs)
    except (Exception, SystemExit):
      if failure is not None:
        raise failure from None
      enabled = False
      LOG.exception("Bypassing failed ZeroG hook %s", label)
      # Never replay side effects when a wrapper fails after calling through.
      return result if called else original(*args, **kwargs)
    if failure is not None:
      raise failure
    return value

  return invoke


def wrap_async(original, callback, settings, label):
  enabled = True

  @wraps(original)
  async def invoke(*args, **kwargs):
    nonlocal enabled
    if not enabled:
      return await original(*args, **kwargs)
    called = False
    result = failure = None

    async def next_call(*a, **kw):
      nonlocal called, result, failure
      if called:
        raise ValueError("A hook can call the next function only once")
      called = True
      try:
        result = await original(*a, **kw)
        return result
      except BaseException as error:
        failure = error
        raise

    try:
      value = await callback(next_call, settings, *args, **kwargs)
    except (Exception, SystemExit):
      if failure is not None:
        raise failure from None
      enabled = False
      LOG.exception("Bypassing failed ZeroG hook %s", label)
      return result if called else await original(*args, **kwargs)
    if failure is not None:
      raise failure
    return value

  return invoke


def location(manifest):
  return f"{DIRECTORY}/{manifest}.py"


@cache
def load(file, sha):
  code = file.read_bytes()
  if file.is_symlink() or hashlib.sha256(code).hexdigest() != sha:
    raise ValueError("ZeroG hook code changed")
  name = "zerog_" + file.stem
  module = ModuleType(name)
  module.__file__ = str(file)
  sys.modules[name] = module
  try:
    exec(compile(code, str(file), "exec"), vars(module))
  except BaseException:
    sys.modules.pop(name, None)
    raise
  return module


class HookLoader(SourceFileLoader):
  def exec_module(self, module):
    super().exec_module(module)
    for target, file, sha, opts, settings, label in self.hooks:
      name, _, kind = target.partition("@")
      owner = module
      *classes, field = name.split(".")
      try:
        for part in classes:
          owner = vars(owner)[part]
        raw = vars(owner)[field]
      except KeyError:
        raise ImportError(f"Missing ZeroG hook target: {label}") from None
      if kind in ("get", "set") and type(raw) is property:
        func = raw.fget if kind == "get" else raw.fset
        bind = raw.getter if kind == "get" else raw.setter
      elif isinstance(raw, (classmethod, staticmethod)):
        func, bind = raw.__func__, type(raw)
      else:
        func, bind = raw, None
      if (not inspect.isfunction(func) or func.__module__ != module.__name__ or func.__qualname__ != name or
          inspect.iscoroutinefunction(func) != (kind == "async") or (kind in ("get", "set") and type(raw) is not property)):
        raise ImportError(f"ZeroG hook target changed: {label}")
      if file is None:
        callback = opts["callback"]
      elif "extension" in opts:
        from openpilot.starpilot.software.zerog_extensions import BINDINGS, code_module, spec
        base, item, items = opts["extension"]
        callback = getattr(code_module(base, item, items, "hooks"), opts["handler"])
        if module.__name__ + ":" + target == BINDINGS["road.render"] and "head_pose" in spec(item)["access"]:
          from openpilot.starpilot.software.zerog_pose import with_head_pose
          callback = with_head_pose(callback)
      else:
        callback = getattr(load(file, sha), opts["handler"])
      wrapper = wrap_async if kind == "async" else wrap
      wrapped = wrapper(func, callback, settings, label)
      setattr(owner, field, bind(wrapped) if bind else wrapped)


class HookFinder:
  def __init__(self, hooks):
    self.hooks = hooks

  def find_spec(self, fullname, path, target=None):
    if fullname not in self.hooks:
      return None
    spec = PathFinder.find_spec(fullname, path)
    if spec is None or type(spec.loader) is not SourceFileLoader or not spec.origin.endswith("/" + fullname.replace(".", "/") + ".py"):
      raise ImportError(f"Missing ZeroG hook module {fullname}")
    spec.loader = HookLoader(fullname, spec.origin)
    spec.loader.hooks = self.hooks[fullname]
    return spec


def plan(item):
  entry = next(f for f in item["files"] if f["path"] == "hooks.py")
  targets = dict(item["port"]["targets"])
  for name in item.get("skippedHooks", []):
    if name not in targets or not options(targets[name]).get("optional"):
      raise ValueError("Only optional hooks can be skipped")
    del targets[name]
  if not targets:
    raise ValueError("No hook targets remain")
  return [item["manifest"], entry["sha256"], targets]


def install(slot, root=ROOT):
  if not re.fullmatch("[a-f0-9]{64}", slot):
    return
  directory = root / "ports" / slot / DIRECTORY
  extended = (directory.parent / ".zerog-extensions/hooks").is_file()
  if not directory.is_dir() and not extended:
    return
  state = read_state(root)
  active = [p for p in state["installed"] if p["enabled"] and p.get("slot") == slot and p.get("port", {}).get("hooks")]
  if not active and not extended:
    return
  if active and (directory.is_symlink() or json.loads((directory / "index.json").read_bytes()) != [plan(p) for p in active]):
    raise ValueError("ZeroG hook list changed")
  hooks = {}
  for item in active:
    manifest, sha, targets = plan(item)
    if item.get("consent") != manifest or not re.fullmatch("[a-f0-9]{64}", manifest):
      raise ValueError("Missing ZeroG hook consent")
    file = directory / (manifest + ".py")
    settings = dict(item.get("settingValues", {}))
    for target, value in targets.items():
      opts = options(value)
      if "when" in opts and settings.get(opts["when"]) is not True:
        continue
      module, name = target.split(":")
      if module in sys.modules:
        raise ImportError(f"ZeroG hook target imported too early: {module}")
      hooks.setdefault(module, []).append((name, file, sha, opts, settings, item["id"] + " " + target))
  if extended:
    from openpilot.starpilot.software.zerog_extensions import register
    register(directory.parent, state, hooks)
  if not hooks:
    return
  for chain in hooks.values():
    # Stable order keeps the latest install outermost for equal priorities.
    chain.sort(key=lambda hook: hook[3].get("priority", 0))
  sys.meta_path.insert(0, HookFinder(hooks))


if __name__ == "__main__":
  # Separate, time-limited installation check, after local approval.
  path = Path(sys.argv[1])
  plugin = load(path, hashlib.sha256(path.read_bytes()).hexdigest())
  for target, value in json.loads(sys.argv[2]).items():
    callback = options(value)["handler"]
    function = getattr(plugin, callback)
    if not inspect.isfunction(function) or inspect.iscoroutinefunction(function) != target.endswith("@async"):
      raise ValueError(f"Invalid hook handler {callback}")
