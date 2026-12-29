"""ZeroG Hooks API 1. Attach wrappers only to declared Python definitions in the verified boot slot."""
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
TARGET = re.compile(rf"((?:openpilot|opendbc[.]car)(?:[.]{IDENT})+):({IDENT}(?:[.]{IDENT})*)")
LOG = logging.getLogger("zerog.hooks")


def source_path(target):
  from openpilot.starpilot.software import zerog_system
  match = TARGET.fullmatch(target)
  if not match or len(target) > 240 or "__" in target:
    raise ValueError(f"Invalid hook target {target}. Use module:Class.method or module:function")
  path = ("opendbc_repo/" if target.startswith("opendbc.") else "") + match[1].replace(".", "/") + ".py"
  if (not zerog_system.supported(path, False) or path.startswith(("openpilot/system/manager/", "openpilot/starpilot/drive_state/",
      "openpilot/starpilot/galaxy/module_api", "openpilot/starpilot/connect/", "openpilot/system/athena/"))):
    raise ValueError(f"Protected hook target {target}")
  return path


def validate(rule, paths):
  targets = rule["targets"]
  if (type(rule["hooks"]) is not int or rule["hooks"] != 1 or rule["platforms"] or rule["dashcam"] or rule["firmware"] or
      paths != ["hooks.py"] or type(targets) is not dict or not 1 <= len(targets) <= 64):
    raise ValueError("Hooks API 1 requires hooks.py, 1–64 targets and no vehicle or firmware changes")
  for target, handler in targets.items():
    if type(target) is not str or type(handler) is not str or len(handler) > 80 or not re.fullmatch(IDENT, handler):
      raise ValueError("Invalid hook declaration")
    source_path(target)


def definition(raw, name, label):
  try:
    node = ast.parse(raw)
    parts = name.split(".")
    for index, part in enumerate(parts):
      matches = [n for n in node.body if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name == part]
      if len(matches) != 1 or (index != len(parts) - 1 and not isinstance(matches[0], ast.ClassDef)):
        raise ValueError
      node = matches[0]
    if (not isinstance(node, ast.FunctionDef) or
        any(not isinstance(d, ast.Name) or d.id not in ("staticmethod", "classmethod") for d in node.decorator_list) or
        any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(node))):
      raise ValueError
    return node
  except (ValueError, SyntaxError, RecursionError) as exc:
    raise ValueError(f"Missing or unsupported Python definition for {label}") from exc


def check(targets, code, source):
  # Catalog and update checks never import the target or execute a downloaded handler.
  for target, handler in targets.items():
    args = definition(code, handler, handler).args
    if (len(args.posonlyargs + args.args) != 2 or not args.vararg or not args.kwarg or args.kwonlyargs):
      raise ValueError(f"Use def {handler}(next_call, settings, *args, **kwargs) in hooks.py")
    path = source_path(target)
    try:
      raw = source(path)
    except OSError as exc:
      raise ValueError(f"Missing hook target {target}") from exc
    definition(raw, target.split(":")[1], target)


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
    for name, file, sha, handler, settings, label in self.hooks:
      owner = module
      *classes, field = name.split(".")
      for part in classes:
        owner = vars(owner)[part]
      raw = vars(owner)[field]
      descriptor = isinstance(raw, (classmethod, staticmethod))
      func = raw.__func__ if descriptor else raw
      if not inspect.isfunction(func) or func.__module__ != module.__name__ or func.__qualname__ != name:
        raise ImportError(f"ZeroG hook target changed: {label}")
      wrapped = wrap(func, getattr(load(file, sha), handler), settings, label)
      setattr(owner, field, type(raw)(wrapped) if descriptor else wrapped)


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
  return [item["manifest"], entry["sha256"], item["port"]["targets"]]


def install(slot, root=ROOT):
  if not re.fullmatch("[a-f0-9]{64}", slot):
    return
  directory = root / "ports" / slot / DIRECTORY
  if not directory.is_dir():
    return
  state = read_state(root)
  active = [p for p in state["installed"] if p["enabled"] and p.get("slot") == slot and p.get("port", {}).get("hooks")]
  if not active:
    return
  if directory.is_symlink() or json.loads((directory / "index.json").read_bytes()) != [plan(p) for p in active]:
    raise ValueError("ZeroG hook list changed")
  hooks = {}
  for item in active:
    manifest, sha, targets = plan(item)
    if item.get("consent") != manifest or not re.fullmatch("[a-f0-9]{64}", manifest):
      raise ValueError("Missing ZeroG hook consent")
    file = directory / (manifest + ".py")
    settings = dict(item.get("settingValues", {}))
    for target, handler in targets.items():
      module, name = target.split(":")
      if module in sys.modules:
        raise ImportError(f"ZeroG hook target imported too early: {module}")
      hooks.setdefault(module, []).append((name, file, sha, handler, settings, item["id"] + " " + target))
  sys.meta_path.insert(0, HookFinder(hooks))


if __name__ == "__main__":
  # Separate, time-limited installation check, after local approval.
  path = Path(sys.argv[1])
  plugin = load(path, hashlib.sha256(path.read_bytes()).hexdigest())
  for callback in json.loads(sys.argv[2]).values():
    if not inspect.isfunction(getattr(plugin, callback)):
      raise ValueError(f"Invalid hook handler {callback}")
