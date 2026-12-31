"""Combine ZeroG source modules and build a separate checkout without editing the working install."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from openpilot.starpilot.software import zerog_registry as registry


def git(repo, *args, env=None, data=None):
  return subprocess.run(["git", "--no-optional-locks", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "-c", "core.hooksPath=/dev/null",
                         "-C", str(repo), *args], input=data, capture_output=True, env=env,
                        timeout=600 if args[0] == "checkout-index" else 30, check=True).stdout


def revision(repo, name):
  return git(repo, "rev-parse", "--verify", "--end-of-options", name + "^{commit}").decode().strip()


def changed(repo, base, target):
  return set(git(repo, "diff", "--name-only", "--no-renames", "-z", base, target, "--").decode().split("\0")) - {""}


BOARD_MAIN = "panda/board/main.c"


WEB_MANIFEST = "openpilot/starpilot/galaxy/web/manifest.webmanifest"


def media_file(path):
  if path.startswith(("openpilot/selfdrive/assets/sounds/", "openpilot/starpilot/galaxy/web/assets/")) and path.endswith(".wav"):
    return True
  return path.startswith(("openpilot/selfdrive/assets/", "openpilot/starpilot/ui/", "openpilot/starpilot/galaxy/web/assets/")) and path.endswith(
    (".png", ".jpg", ".jpeg"))


def validate_payload(name, raw):
  if name.startswith((".zerog-extensions/", "extension/")):
    name = "openpilot/starpilot/galaxy/web/assets/" + name.rsplit("/", 1)[-1]
  if not media_file(name):
    validate_text(name, raw)
    if name.startswith("openpilot/starpilot/galaxy/") and name.endswith(".py"):
      from openpilot.starpilot.software import zerog_system
      if zerog_system.is_handler(name):
        zerog_system.check_handler_source(name, raw)
    return

  import io
  audio = name.endswith(".wav")
  if audio:
    import wave
    format_error = wave.Error
  else:
    from PIL import Image
    format_error = Image.DecompressionBombError
  try:
    if len(raw) > 6 * 1024**2:
      raise ValueError("Asset exceeds 6 MiB")
    if audio:
      with wave.open(io.BytesIO(raw)) as sound:
        frames = sound.getnframes()
        if (sound.getparams()[:3] != (1, 2, 48000) or not 0 < frames <= 480000 or
            len(sound.readframes(frames)) != frames * 2):
          raise ValueError("Use up to 10 seconds of 48 kHz mono 16-bit PCM")
    else:
      formats = ["PNG" if name.endswith(".png") else "JPEG"]
      with Image.open(io.BytesIO(raw), formats=formats) as image:
        if max(image.size) > 4096 or image.width * image.height > 4194304 or getattr(image, "is_animated", False):
          raise ValueError("Use a single image up to 4096 pixels per side and 4 megapixels")
        image.verify()
      with Image.open(io.BytesIO(raw), formats=formats) as image:
        image.load()
  except (ValueError, OSError, SyntaxError, EOFError, format_error) as exc:
    raise ValueError(f"Invalid module asset in {name}: {exc}") from exc


def validate_text(name, raw):
  if b"\0" in raw:
    raise ValueError(f"Expected text source in {name}")
  try:
    text = raw.decode("utf-8")
    if name.endswith(".py"):
      compile(raw, name, "exec")
    elif name.endswith(".json") or name == WEB_MANIFEST:
      def invalid_number(value):
        raise ValueError("Non-finite JSON number")

      def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
          raise ValueError("Duplicate JSON key")
        return obj

      data = json.loads(text, parse_constant=invalid_number, object_pairs_hook=unique)
      if name == WEB_MANIFEST:
        if not isinstance(data, dict) or any(data.get(k) != "./" for k in ("id", "scope", "start_url")):
          raise ValueError("Keep the Galaxy app identity, launch URL and scope")
        icons = data.get("icons", [])
        if not isinstance(icons, list) or not all(isinstance(icon, dict) and isinstance(icon.get("src"), str) and
            re.fullmatch(r"[.]/assets/[a-zA-Z0-9_-]+[.](?:png|svg|jpg)", icon["src"]) for icon in icons):
          raise ValueError("Use local Galaxy icons")
    elif name.endswith(".toml"):
      import tomllib
      tomllib.loads(text)
    elif name.endswith(".csv"):
      import csv
      import io
      try:
        for _ in csv.reader(io.StringIO(text), strict=True):
          pass
      except csv.Error as exc:
        raise ValueError("Malformed CSV") from exc
  except (ValueError, RecursionError, SyntaxError) as exc:
    raise ValueError(f"Invalid module source in {name}") from exc


def controller(path):
  return bool(re.fullmatch(r"openpilot/selfdrive/(?:car/card|controls/(?:controlsd|plannerd|lib/[a-z][a-z0-9_]*)|selfdrived/selfdrived)[.]py", path))


def check_board_startup(original, proposed):
  # Keep the release entry point, initialization order and safety/watchdog setup intact.
  begin = original.index(b"  current_board->init();\n")
  end = original.index(b"  // init to SILENT and can silent\n", begin)
  suffix = original[end:]
  if not proposed.startswith(original[:begin]) or not proposed.endswith(suffix):
    raise ValueError("Only Panda board initialization can be extended")
  middle = iter(proposed[begin:-len(suffix)].splitlines(keepends=True))
  if not all(line in middle for line in original[begin:end].splitlines(keepends=True)):
    raise ValueError("Keep the release board initialization steps in order")


def generated(path):
  return (path in ("prebuilt", "prebuilt.json", "openpilot/selfdrive/pandad/pandad", "openpilot/system/camerad/camerad",
                   "openpilot/tools/replay/replay", "openpilot/starpilot/flm/_primitive_walk.binding.json") or
          path.startswith(("panda/board/obj/", "openpilot/cereal/gen/", "openpilot/selfdrive/locationd/models/generated/",
                           "openpilot/selfdrive/controls/lib/longitudinal_mpc_lib/c_generated_code/")) or
          path == "openpilot/selfdrive/controls/lib/longitudinal_mpc_lib/acados_ocp_long.json" or
          re.fullmatch(r"openpilot/system/loggerd/(bootlog|encoderd|loggerd)", path) is not None or
          path.endswith((".so", ".a", ".o", ".bin", ".bin.signed")))


def compatibility(paths, delta):
  """Conservative triage only. A clean merge does not qualify vehicle behavior."""
  own = set(paths)
  direct = sorted(own & delta)
  if direct:
    return "Review overlapping files", direct
  if not delta:
    return "Same base", []
  safety = "opendbc_repo/opendbc/safety/"
  vehicle = "opendbc_repo/opendbc/car/"
  host = "openpilot/selfdrive/pandad/"
  related = set()
  firmware = set()
  # A brand-local safety mode has a narrower dependency set than shared board code.
  def brand(path):
    match = re.match(r"(?:opendbc_repo/opendbc/(?:safety/modes/|car/)|openpilot/starpilot/car/)(honda|subaru|toyota|hyundai|ford|tesla|gm)[/_.]", path)
    return match[1] if match else None

  vehicle_paths = (safety, vehicle, "panda/", host, "openpilot/selfdrive/car/", "openpilot/selfdrive/controls/", "openpilot/starpilot/car/")
  scoped = {brand(p) for p in own if p.startswith(vehicle_paths)}
  for entry in delta:
    if generated(entry):
      if entry.startswith("panda/board/obj/"):
        firmware.add(entry)
      continue
    if any(entry.startswith(p.rpartition("/")[0] + "/") for p in own if not p.startswith(vehicle_paths)):
      related.add(entry)
    if not scoped or entry.startswith(("openpilot/starpilot/galaxy/", "openpilot/starpilot/ui/", safety + "tests/", vehicle + "tests/")):
      continue
    if None not in scoped and brand(entry) and brand(entry) not in scoped:
      if entry.startswith(safety):
        firmware.add(entry)
      continue
    if entry.startswith((safety, vehicle, "panda/", host, "openpilot/cereal/", "openpilot/selfdrive/", "openpilot/starpilot/")) or entry in (
        "SConstruct", "upstream-sync.json", "launch_env.sh", "uv.lock"):
      related.add(entry)
  if related:
    return "Review changed dependencies", sorted(related)
  if firmware and any(p.startswith((safety, "panda/")) for p in paths):
    return "Rebuild and revalidate Panda", sorted(firmware)
  return "No direct conflict found", []


def development_file(path):
  return ("/tests/" in path or "/test/" in path or Path(path).name.startswith("test_") or
          path.startswith(("tools/diagnostics/", "tests/", "test/", ".github/", ".vscode/", "docs/", "ci-results/")) or
          Path(path).name in {".gitignore", ".gitattributes", ".editorconfig", "Jenkinsfile"})


def relocated_paths(repo, base, target, paths):
  # Earlier releases kept source directories at the root, with links under openpilot/.
  roots = {p.split("/", 1)[0] for p in paths} & {"cereal", "common", "selfdrive", "starpilot", "system"}
  if not roots or base == target:
    return set()

  def trees(commit):
    names = sorted(roots | {"openpilot/" + name for name in roots})
    return set(git(repo, "ls-tree", "-d", "--name-only", commit, "--", *names).decode().splitlines())

  old, new = trees(base), trees(target)
  moved = {name for name in roots if name in old and "openpilot/" + name not in old and "openpilot/" + name in new}
  result = {p for p in paths if p.split("/", 1)[0] in moved}
  if any("openpilot/" + p in paths for p in result):
    raise ValueError("The module contains both the old and new path for the same file")
  return result


def export(repo, base, tip, output, *, experimental, runtime_only=False):
  base, tip = revision(repo, base), revision(repo, tip)
  paths = {p for p in changed(repo, base, tip) if not generated(p)}
  excluded = sorted(p for p in paths if runtime_only and development_file(p))
  paths.difference_update(excluded)
  if not paths:
    raise ValueError("No source changes. Generated firmware and build receipts are excluded.")
  if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", output.name):
    raise ValueError("Invalid module ID")
  files = []
  deleted = []
  requires = {}
  for p in sorted(paths):
    old = git(repo, "ls-tree", base, "--", p)
    if old and (p.startswith(("opendbc_repo/opendbc/", "openpilot/starpilot/car/")) or controller(p) or p == BOARD_MAIN):
      requires[p] = old.split()[2].decode()
    row = git(repo, "ls-tree", tip, "--", p)
    if not row:
      deleted.append(p)
      continue
    if not row.startswith((b"100644 blob ", b"100755 blob ")) or not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", v) for v in p.split("/")):
      raise ValueError(f"Unsupported module file {p}")
    files.append((p, git(repo, "show", tip + ":" + p), row.startswith(b"100755")))
  name = git(repo, "log", "--no-walk", "--format=%s", tip).decode().strip()
  if type(experimental) is not bool:
    raise ValueError("Set experimental to true or false")
  metadata = {"experimental": experimental, "id": output.name, "name": name[:96], "version": "0.1.0", "description": name[:600], "base": base, "revision": tip,
              "author": git(repo, "log", "--no-walk", "--format=%an", tip).decode().strip(), "deleted": deleted}
  if requires:
    metadata["requires"] = requires
  output.mkdir(parents=True)
  for p, content, executable in files:
    path = output / "files" / p
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if executable:
      path.chmod(0o755)
  (output / "module.json").write_text(json.dumps(metadata, indent=2) + "\n")
  return {"module": output.name, "files": len(files), "deleted": deleted, "base": base, "revision": tip,
          **({"developmentOnly": excluded} if runtime_only else {})}


def compose(repo, modules, target, output, *, checkout=None):
  """Build a three-way merge in disposable indexes and an isolated Git object store."""
  target = revision(repo, target)
  reports = []
  with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    objects = root / "objects"
    objects.mkdir()
    env = dict(os.environ, GIT_OBJECT_DIRECTORY=str(objects),
               GIT_ALTERNATE_OBJECT_DIRECTORIES=git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects").decode().strip())

    def index(which, *args, data=None):
      return git(repo, *args, env=dict(env, GIT_INDEX_FILE=str(root / which)), data=data)

    index("combined", "read-tree", target)
    for directory in modules:
      if (directory / "files").is_symlink() or (directory / "module.json").is_symlink():
        raise ValueError("Symlinks are unsupported")
      manifest = json.loads((directory / "module.json").read_bytes())
      base = revision(repo, manifest["base"])
      index("module", "read-tree", base)
      paths = set()
      for path in (directory / "files").rglob("*"):
        if path.is_symlink():
          raise ValueError("Symlinks are unsupported")
        if not path.is_file():
          continue
        p = path.relative_to(directory / "files").as_posix()
        if p.startswith("pictures/"):
          continue
        if generated(p) or not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", v) for v in p.split("/")):
          raise ValueError(f"Unsupported module file {p}")
        paths.add(p)
        sha = index("module", "hash-object", "-w", "--stdin", data=path.read_bytes()).decode().strip()
        mode = "100755" if path.stat().st_mode & 0o111 else "100644"
        index("module", "update-index", "--add", "--cacheinfo", mode, sha, p)
      for p in manifest.get("deleted", []):
        if generated(p) or p in paths or not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", v) for v in p.split("/")):
          raise ValueError(f"Invalid deletion {p}")
        paths.add(p)
        index("module", "update-index", "--force-remove", "--", p)
      moved = relocated_paths(repo, base, target, paths)
      status, reasons = compatibility(paths, changed(repo, base, target))
      try:
        for group, options in ((paths - moved, []), (moved, ["--directory=openpilot"])):
          if not group:
            continue
          patch = index("module", "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--cached", "--binary", "--full-index",
                        base, "--", *sorted(group))
          if patch:
            index("combined", "apply", "--cached", "--3way", "--whitespace=nowarn", *options, "-", data=patch)
      except subprocess.CalledProcessError as e:
        unmerged = index("combined", "ls-files", "--unmerged", "-z").decode().split("\0")
        paths = sorted({line.split("\t", 1)[1] for line in unmerged if line})
        reason = ", ".join(paths) or e.stderr.decode(errors="replace")[-1024:]
        raise ValueError(f"Module conflict in {directory.name}: {reason}") from e
      reports.append({"module": directory.name, "status": status, "changes": reasons[:30],
                      **({"relocated": {p: "openpilot/" + p for p in sorted(moved)}} if moved else {})})
    merged = index("combined", "diff", "--no-ext-diff", "--no-textconv", "--cached", "--binary", "--full-index", target, "--")
    if output is not None:
      with output.open("xb") as file:
        file.write(merged)
    report = {"target": target, "modules": reports, "patchBytes": len(merged), "patchSha256": hashlib.sha256(merged).hexdigest()}
    if checkout is not None:
      if not merged:
        raise ValueError("No source changes to build")
      report["tree"] = index("combined", "write-tree").decode().strip()
      report["changed"] = index("combined", "diff", "--cached", "--name-only", "-z", target, "--").decode().split("\0")[:-1]
      # Detached metadata lets the normal Panda builder identify the pinned release.
      # Keep all writes, including Git's index, outside the developer's checkout.
      meta = checkout / ".git"
      (meta / "refs").mkdir(parents=True)
      (meta / "HEAD").write_text(target + "\n")
      shutil.copytree(objects, meta / "objects")
      (meta / "objects/info").mkdir(exist_ok=True)
      (meta / "objects/info/alternates").write_text(env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] + "\n")
      shutil.copyfile(root / "combined", meta / "index")
      local = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
      local.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
      git(checkout, "checkout-index", "--all", env=local)
    return report


def check_native_build(work, changed, env):
  # Only the explicit, trusted developer build can execute the combined tree's tests.
  if any(path.startswith(("opendbc_repo/opendbc/safety/", "panda/")) for path in changed):
    # Run this builder's checker against the target. Older targets silently ignore unknown CLI commands.
    checker = Path(__file__).resolve().parents[1] / "software/zerog_native.py"
    subprocess.run([sys.executable, "-B", str(checker), "safety-all"],
                   cwd=work, env=dict(env, SAFETY_UBSAN_TRAP="1", TMPDIR=env["HOME"], OPENBLAS_NUM_THREADS="1"), check=True, timeout=3600)


def build(repo, modules, target, output, *, run_build=False):
  """Prepare a complete source tree. Only explicitly trusted builds execute the combined sources."""
  output = output.absolute()
  if output.exists() or output.is_symlink() or output.resolve().is_relative_to(repo.resolve()):
    raise ValueError("Choose a new output directory outside the checkout")
  with tempfile.TemporaryDirectory(dir=output.parent, prefix=".zerog-") as tmp:
    work = Path(tmp) / "source"
    report = compose(repo, modules, target, None, checkout=work)
    for path in ("prebuilt", "prebuilt.json"):
      (work / path).unlink(missing_ok=True)
    for name in report["changed"]:
      path = work / name
      if path.is_file() and name.endswith(".py"):
        compile(path.read_bytes(), name, "exec")
    if any(p.endswith(".capnp") for p in report["changed"]):
      schemas = ["openpilot/cereal/log.capnp", *(p for p in report["changed"] if p.endswith(".capnp"))]
      # Even a clean three-way merge can reuse a field number in the same struct.
      args = ["capnp", "compile", "-o-", "-Iopenpilot/cereal", "-Iopendbc_repo/opendbc/car",
              *dict.fromkeys(p for p in schemas if (work / p).is_file())]
      if len(args) > 5:
        subprocess.run(args, cwd=work, check=True, stdout=subprocess.DEVNULL, timeout=60)
    if run_build:
      from openpilot.starpilot.software.zerog_system import LINKS
      # Use the builder's toolchain. Do not inherit a live checkout, signing keys or device Params.
      env = {"PATH": os.environ["PATH"], "HOME": tmp, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
             "PYTHONPATH": os.pathsep.join([str(work), *(str(work / (name + "_repo")) for name in LINKS)]),
             "PARAMS_ROOT": str(Path(tmp) / "params"), "SCONS_CACHE": str(Path(tmp) / "cache"),
             "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0"}
      for args in (["-c"], ["-j2"]):
        subprocess.run(["scons", *args], cwd=work, env=env, check=True, timeout=3600)
      check_native_build(work, report["changed"], env)
    if output.exists() or output.is_symlink():
      raise ValueError("Output already exists")
    work.rename(output)
    return {**report, "output": str(output), "built": run_build}


def pack_port(repo, modules, output, metadata, platforms, dashcam, profiles, *, system=False, safety_mode=None):
  """Reduce one or more reviewed source layers to a single exact-release port."""
  from openpilot.starpilot.galaxy import zerog as zg
  from openpilot.starpilot.software import zerog_system
  from openpilot.starpilot.software.zerog_native import MAX_SOURCE, MAX_SYSTEM_SOURCE, supported
  spec = zg.decode(metadata.read_bytes())
  if (output.exists() or output.is_symlink() or spec["id"] != output.name or not re.fullmatch(zg.SLUG, output.name) or
      spec.keys() - {"id", "name", "version", "description", "author", "notes", "testedOn", "categories", "discord", "issues", "settings",
                     "channel", "experimental", "requiredProvider", "depends", "conflicts"}):
    raise ValueError("Use a new output folder named for the module ID and supply only package metadata")
  if type(spec.get("experimental")) is not bool:
    raise ValueError("Set experimental to true or false in the package metadata")
  if type(spec.get("issues", False)) is not bool:
    raise ValueError("Set issues to true if the project accepts bug reports")
  if "discord" in spec and not (isinstance(spec["discord"], str) and re.fullmatch(zg.DISCORD, spec["discord"])):
    raise ValueError("Enter a Discord username without the @")
  labels = spec.get("categories", [])
  if not (isinstance(labels, list) and len(labels) <= 3 and all(v in zg.plan.CATEGORIES for v in labels) and len(set(labels)) == len(labels)):
    raise ValueError("Choose up to three different ZeroG categories")
  target = revision(repo, "HEAD")
  with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
    tmp = Path(tmp)
    dest = tmp / output.name
    dest.mkdir()
    patch = tmp / "sources.patch"
    report = compose(repo, modules, target, patch)
    if not report["patchBytes"]:
      raise ValueError("No changes to package")
    objects = tmp / "objects"
    objects.mkdir()
    env = dict(os.environ, GIT_OBJECT_DIRECTORY=str(objects), GIT_INDEX_FILE=str(tmp / "index"),
               GIT_ALTERNATE_OBJECT_DIRECTORIES=git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects").decode().strip())

    def staged(*args):
      return git(repo, *args, env=env)

    staged("read-tree", target)
    staged("apply", "--cached", "--whitespace=nowarn", str(patch.absolute()))
    paths = staged("diff", "--cached", "--name-only", "--no-renames", "-z", target, "--").decode().split("\0")[:-1]
    allowed = zerog_system.supported if system else supported
    blocked = [p for p in paths if not allowed(p, bool(profiles))]
    if blocked:
      raise ValueError("These paths require a separate build or a Panda profile: " + ", ".join(blocked))
    if staged("diff", "--cached", "--diff-filter=D", "--name-only", target, "--"):
      raise ValueError("An installable port cannot delete release files")
    if safety_mode is not None and (not system or not profiles):
      raise ValueError("Use --safety-mode with --system and --profile")
    spec.update(base=target, requires={})
    entries = []
    for path in paths:
      row = git(repo, "ls-tree", target, "--", path)
      if row:
        spec["requires"][path] = row.split()[2].decode()
      raw = staged("show", ":" + path)
      validate_payload(path, raw)
      if path == registry.SCHEMA:
        registry.number(safety_mode, git(repo, "show", target + ":" + path), raw)
      if system and path in (BOARD_MAIN, zerog_system.MANAGER):
        zerog_system.check_replacement(path, git(repo, "show", target + ":" + path), raw)
      elif path == BOARD_MAIN:
        check_board_startup(git(repo, "show", target + ":" + path), raw)
      out = dest / "files" / path
      out.parent.mkdir(parents=True, exist_ok=True)
      out.write_bytes(raw)
      entries.append({"path": path, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    if sum(e["size"] for e in entries) > (MAX_SYSTEM_SOURCE if system else MAX_SOURCE):
      raise ValueError("Combined port exceeds the device size limit")
    registry.validate(safety_mode, paths, spec["requires"])
    manifest = dest / "module.json"
    if safety_mode:
      spec["port"] = {"safetyMode": safety_mode}
    manifest.write_bytes(zg.encode(spec))
    firmware = firmware_receipts(repo, dest, profiles, system=system) if profiles else {}
    spec.update(port={"platforms": platforms, "dashcam": dashcam, "firmware": firmware})
    if system:
      spec["port"]["system"] = True
      if safety_mode:
        spec["port"]["safetyMode"] = safety_mode
    zg.package({"host": "github", "project": "", "commit": target}, dict(spec, files=entries))
    manifest.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n")
    dest.rename(output)
    return {**report, "port": spec["port"], "files": len(entries), "output": str(output)}


def firmware_receipts(repo, directory, profiles, *, system=False):
  """Build from a local developer checkout. Never run module build scripts."""
  import io
  import shutil
  import tarfile
  from openpilot.starpilot.software.zerog_native import DBC, build_panda, supported, valid_profile
  base = revision(repo, "HEAD")
  manifest = json.loads((directory / "module.json").read_bytes())
  from openpilot.starpilot.software import zerog_system
  system = system or manifest.get("port", {}).get("system") is True
  allowed = zerog_system.supported if system else supported
  if manifest["base"] != base or not profiles or not all(valid_profile(name) for name in profiles):
    raise ValueError("Check out the module's exact StarPilot base and specify supported Panda profiles")
  with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp)
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", base, "--", DBC, "panda", "upstream-sync.json"))) as archive:
      archive.extractall(work, filter="data")
    shutil.rmtree(work / "panda/board/obj")
    files = directory / "files"
    mode = manifest.get("port", {}).get("safetyMode")
    if mode is not None:
      header, test = registry.files(mode)
      if not system or any((work / name).exists() or not (files / name).is_file() for name in (header, test)):
        raise ValueError("New modes require a system build and new header and test files")
      model = registry.number(mode, (work / registry.SCHEMA).read_bytes(), (files / registry.SCHEMA).read_bytes())
      registry.register(work, mode, model)
    for path in files.rglob("*"):
      name = path.relative_to(files).as_posix()
      if path.is_symlink():
        raise ValueError("Unsupported link in module")
      if not path.is_file() or name.startswith("pictures/"):
        continue
      if not allowed(name, True):
        raise ValueError(f"Unsupported native source file {name}")
      if name == BOARD_MAIN:
        (zerog_system.check_board if system else check_board_startup)((work / name).read_bytes(), path.read_bytes())
        shutil.copyfile(path, work / name)
      elif name.startswith(DBC + "/safety/"):
        shutil.copyfile(path, work / name)
    env = {"PATH": os.environ["PATH"], "HOME": tmp, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
           "PYTHONPATH": os.pathsep.join([str(work / "opendbc_repo"), str(repo)]), "GIT_WORK_TREE": tmp,
           "GIT_DIR": git(repo, "rev-parse", "--absolute-git-dir").decode().strip(), "GIT_OPTIONAL_LOCKS": "0"}
    return {key: build_panda(work, env, lambda: True, key) for key in sorted(set(profiles))}


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--repo", type=Path, default=Path.cwd())
  commands = parser.add_subparsers(dest="action", required=True)
  create = commands.add_parser("export")
  create.add_argument("base")
  create.add_argument("revision")
  create.add_argument("output", type=Path)
  create.add_argument("--experimental", choices=("true", "false"), required=True)
  create.add_argument("--runtime-only", action="store_true", help="List tests and diagnostic tools separately and leave them in the source repo")
  for action in ("compose", "stage", "build"):
    command = commands.add_parser(action)
    command.add_argument("target")
    command.add_argument("modules", nargs="+", type=Path)
    command.add_argument("--output", type=Path, required=action != "compose")
    if action == "build":
      command.add_argument("--trust-source", action="store_true", required=True,
                           help="Execute reviewed source in a disposable developer build environment")
  pack = commands.add_parser("pack-port")
  pack.add_argument("modules", nargs="+", type=Path)
  pack.add_argument("--metadata", type=Path, required=True)
  pack.add_argument("--output", type=Path, required=True)
  pack.add_argument("--platform", action="append", default=[], help="Required for vehicle and firmware changes")
  pack.add_argument("--dashcam", action="store_true")
  pack.add_argument("--system", action="store_true", help="Rebuild the complete StarPilot runtime in a separate boot slot")
  pack.add_argument("--safety-mode", help="Register a new safety mode in a system build")
  pack.add_argument("--profile", action="append", default=[])
  firmware = commands.add_parser("firmware")
  firmware.add_argument("module", type=Path)
  firmware.add_argument("profiles", nargs="+")
  args = parser.parse_args()
  try:
    if args.action == "export":
      result = export(args.repo, args.base, args.revision, args.output, experimental=args.experimental == "true", runtime_only=args.runtime_only)
    elif args.action == "pack-port":
      result = pack_port(args.repo, args.modules, args.output, args.metadata, args.platform, args.dashcam, args.profile,
                         system=args.system, safety_mode=args.safety_mode)
    elif args.action == "firmware":
      result = firmware_receipts(args.repo, args.module, args.profiles)
    elif args.action in ("stage", "build"):
      result = build(args.repo, args.modules, args.target, args.output, run_build=args.action == "build")
    else:
      result = compose(args.repo, args.modules, args.target, args.output)
    print(json.dumps(result, indent=2))
  except (ValueError, KeyError, OSError, SyntaxError, subprocess.SubprocessError) as e:
    parser.error(str(e))


if __name__ == "__main__":
  main()
