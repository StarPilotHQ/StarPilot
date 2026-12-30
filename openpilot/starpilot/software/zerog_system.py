"""Build an exact-release system package beside the running install. Only the launcher selects the new tree."""
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import sys

from openpilot.starpilot.software import zerog_registry as registry
from openpilot.starpilot.galaxy.zerog_source import BOARD_MAIN, WEB_MANIFEST, check_board_startup, controller, development_file, generated, git, media_file

# Bootstrap, recovery, updater and Panda verification always come from the release.
PROTECTED = ("openpilot/starpilot/software/", "openpilot/starpilot/zerog", "openpilot/starpilot/galaxy/zerog",
             "openpilot/starpilot/galaxy/trusted_packages.json", "openpilot/starpilot/galaxy/server.py",
             "openpilot/system/updated/", "openpilot/system/ui/text.py", "openpilot/common/text_window.py",
             "openpilot/common/version.py", "openpilot/common/basedir.py", "openpilot/common/prebuilt_manifest.py",
             "openpilot/selfdrive/pandad/", "opendbc_repo/opendbc/bluepilot_lateral/")
LINKS = ("msgq", "opendbc", "rednose", "teleoprtc", "tinygrad", "jetlink")
MODULE_API = "openpilot/starpilot/galaxy/module_api.py"
MANAGER = "openpilot/system/manager/manager.py"


def handler_path(manifest):
  if not re.fullmatch("[0-9a-f]{64}", manifest):
    raise ValueError("Invalid handler manifest")
  return MODULE_API[:-3] + "_" + manifest + ".py"


def is_handler(path):
  return path == MODULE_API or bool(re.fullmatch(re.escape(MODULE_API[:-3]) + r"_[0-9a-f]{64}[.]py", path))


def vendor_module(path):
  """Map a Python source under a release-declared extension to its import name."""
  from openpilot.common.vendor_manifest import EXTENSIONS
  repo, _, relative = path.partition("/")
  if repo in EXTENSIONS and relative.startswith(repo.removesuffix("_repo") + "/") and relative.endswith(".py"):
    parts = relative[:-3].split("/")
    if all(part.isidentifier() and part.isascii() for part in parts):
      return ".".join(parts).removesuffix(".__init__")
  return None


def device_library(path):
  return vendor_module(path) is not None or (path.startswith("openpilot/starpilot/models/") and path.endswith(".py"))


def supported(path, firmware):
  from openpilot.starpilot.software import zerog_policy as policy
  if policy.protected(path) or (path != MODULE_API and is_handler(path)):
    return False
  if path.startswith(registry.TESTS):
    return firmware and bool(re.fullmatch(r"test_[a-z][a-z0-9_]{0,47}[.]py", path.removeprefix(registry.TESTS)))
  if (not all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,79}", part) for part in path.split("/")) or
      path.startswith(PROTECTED) or generated(path) or development_file(path)):
    return False
  if path.startswith(("opendbc_repo/opendbc/safety/", "panda/")):
    return firmware and (path == BOARD_MAIN or bool(re.fullmatch(r"opendbc_repo/opendbc/safety/(?:modes/[a-z0-9_]+|ignition)[.]h", path)))
  if path == WEB_MANIFEST or media_file(path) or vendor_module(path):
    return True
  if path.endswith("/aol_policy.h") and not firmware:
    return False
  return path == "opendbc_repo/MANIFEST.in" or (path.startswith(("openpilot/", "opendbc_repo/opendbc/")) and
    path.endswith((".py", ".pyx", ".pxd", ".c", ".cc", ".cpp", ".h", ".hpp", ".capnp", ".dbc", ".toml", ".json", ".csv",
                   ".js", ".css", ".html", ".svg", ".po", ".pot", ".yaml", ".txt", ".md")))


def check_board(original, proposed):
  # A normal car mode may select the alternate bus by flags. Preserve the exact relay,
  # heartbeat, silence and fallback behavior of the release default case.
  anchor = b"    default:\n      set_intercept_relay(true, false);\n"
  if original.count(anchor) != 1 or proposed.count(anchor) != 1:
    raise ValueError("Unrecognized Panda safety dispatcher")
  prefix = original.split(anchor)[0]
  first, last = proposed.split(anchor)
  if not first.startswith(prefix):
    raise ValueError("Keep the release safety dispatcher intact")
  extra = first[len(prefix):]
  if extra:
    flag = rb"GET_FLAG\(param, [A-Z][A-Z0-9_]*\)"
    branch = (rb"    case SAFETY_([A-Z][A-Z0-9_]*):\n" +
              rb"      set_intercept_relay\(true, false\);\n      heartbeat_counter = 0U;\n      heartbeat_lost = false;\n" +
              rb"(?:      // [A-Za-z0-9 _.,:;()/-]{1,180}\n)?" +
              rb"      if \(" + flag + rb"(?: && !?" + flag + rb")*\) \{\n" +
              rb"        current_board->set_can_mode\(CAN_MODE_OBD_CAN2\);\n      \} else \{\n" +
              rb"        current_board->set_can_mode\(CAN_MODE_NORMAL\);\n      \}\n      can_silent = false;\n      break;\n")
    match = re.fullmatch(branch, extra)
    if not match or match[1] in (b"SILENT", b"NOOUTPUT", b"ELM327", b"ALLOUTPUT"):
      raise ValueError("Only a flag-based car bus selection can extend Panda mode setup")
  check_board_startup(original, prefix + anchor + last)


def check_replacement(path, original, proposed):
  if path == BOARD_MAIN:
    check_board(original, proposed)
  elif path == MANAGER:
    start = original.find(b"    if port:\n      from openpilot.starpilot.software.zerog_native")
    end = original.find(b"    # kick AGNOS", start)
    if start < 0 or end < 0:
      raise ValueError("Rebase manager on a StarPilot release with ZeroG startup confirmation")
    if proposed.count(original[start:end]) != 1 or b'port = os.environ.get("STARPILOT_ZEROG_SLOT")' not in proposed:
      raise ValueError("Keep ZeroG startup confirmation in manager")


class InvalidHandler(ValueError):
  def __init__(self, path):
    super().__init__("Use a synchronous handle(action, data) function in module_api.py.")
    self.path = path


def check_handler_source(path, raw):
  # Catch a plain definition in the catalog and before a full build. A decorator
  # or a later assignment can replace the function, so leave those to preflight.
  import ast
  for node in reversed(ast.parse(raw).body):
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.decorator_list:
      return
    if node.name == "handle":
      args = node.args
      positional = len(args.posonlyargs) + len(args.args)
      if (isinstance(node, ast.AsyncFunctionDef) or positional - len(args.defaults) > 2 or
          (positional < 2 and not args.vararg) or None in args.kw_defaults):
        raise InvalidHandler(path)
      return


def check_handler(path, handle):
  # Check the exact call shape without triggering a module action during installation.
  import inspect
  if not callable(handle):
    raise InvalidHandler(path)
  for fn in (handle, handle.__call__):
    if inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn) or inspect.isgeneratorfunction(fn):
      raise InvalidHandler(path)
  try:
    inspect.signature(handle).bind("action", {})
  except (TypeError, ValueError) as error:
    raise InvalidHandler(path) from error


def check_processes(processes, changed):
  # Import changed process entry points without starting the processes or connecting to the vehicle.
  entries = {p.module for p in processes if getattr(p, "module", None)}
  for path in changed:
    vendor = vendor_module(path)
    if vendor:
      from importlib.util import find_spec
      try:
        spec = find_spec(vendor)
      except (ImportError, ValueError) as exc:
        raise ValueError("Wrong system package import for " + vendor) from exc
      if spec is None or not spec.origin or Path(spec.origin).resolve() != Path.cwd() / path:
        raise ValueError("Wrong system package import for " + vendor)
      continue
    name = path.removesuffix(".py").replace("/", ".")
    if name in entries or controller(path) or is_handler(path):
      module = import_module(name)
      if Path(module.__file__).resolve() != Path.cwd() / path:
        raise ValueError("Wrong system package import for " + name)
      if is_handler(path):
        check_handler(path, getattr(module, "handle", None))
      elif (name in entries or "/lib/" not in path) and not callable(getattr(module, "main", None)):
        raise ValueError("Missing process entry point for " + name)


def checkout(repo, head, dest, work):
  env = dict(os.environ, GIT_INDEX_FILE=str(work / "index"), GIT_NO_LAZY_FETCH="1")
  git(repo, "read-tree", head, env=env)
  git(repo, "checkout-index", "--all", "--prefix=" + str(dest.absolute()) + "/", env=env)
  for name in ("prebuilt", "prebuilt.json"):
    (dest / name).unlink(missing_ok=True)
  for name in LINKS:
    (dest / name).symlink_to(name + "_repo/" + name)


def build(dest, env, allowed, run):
  # Panda applications are built separately for the declared hardware profiles.
  env = dict(env, SCONS_CACHE=str(dest.parent / "cache"), PWD=str(dest), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
  targets = ["openpilot", "opendbc_repo", "rednose_repo", "msgq_repo"]
  for flag in ("-c", "-j2"):
    run(["nice", "-n", "15", "scons", "-Q", flag, *targets], dest, env, allowed, 3600)
  for path in ("openpilot/system/manager/manager.py", "openpilot/selfdrive/pandad/pandad", "openpilot/common/libparams_c.so",
               "openpilot/cereal/gen/cpp/custom.capnp.c++"):
    target = dest / path
    if not target.is_file() or target.is_symlink() or not target.stat().st_size:
      raise ValueError("Incomplete system build. Missing " + path)


def digest(directory):
  # The stock tree and the build contain relative links. Hash the links themselves,
  # never an external target. All executable content and file modes are bound to the slot.
  sha = hashlib.sha256()
  for path in sorted(directory.rglob("*")):
    if path.is_symlink():
      link = os.readlink(path)
      if os.path.isabs(link) or not path.resolve().is_relative_to(directory.resolve()):
        raise ValueError("Unexpected external link in system build")
      content = hashlib.sha256(os.fsencode(link)).digest()
    elif path.is_dir():
      continue
    elif path.is_file():
      with path.open("rb") as file:
        content = hashlib.file_digest(file, "sha256").digest()
    else:
      raise ValueError("Unexpected file in system build")
    sha.update(os.fsencode(path.relative_to(directory)) + b"\0" + path.lstat().st_mode.to_bytes(4, "big") + content)
  return sha.hexdigest()


if __name__ == "__main__":
  # A fresh worker for each request. Module errors must not take down the Galaxy server.
  handler = os.environ.get("STARPILOT_ZEROG_HANDLER")
  path = handler_path(handler) if handler else MODULE_API
  handle = import_module(path[:-3].replace("/", ".")).handle
  directory = Path(sys.argv[1])
  request = json.loads((directory / "input").read_bytes())
  result = handle(request["action"], request["data"])
  if type(result) is not dict:
    raise ValueError("Expected a JSON object from the module")
  (directory / "output").write_text(json.dumps(result, allow_nan=False))
