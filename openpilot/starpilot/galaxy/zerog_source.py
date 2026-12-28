"""Compare ZeroG source inputs and prepare review patches without touching a checkout."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def git(repo, *args, env=None, data=None):
  return subprocess.run(["git", "--no-optional-locks", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "-c", "core.hooksPath=/dev/null",
                         "-C", str(repo), *args], input=data, capture_output=True, env=env, timeout=30, check=True).stdout


def revision(repo, name):
  return git(repo, "rev-parse", "--verify", "--end-of-options", name + "^{commit}").decode().strip()


def changed(repo, base, target):
  return set(git(repo, "diff", "--name-only", "--no-renames", "-z", base, target, "--").decode().split("\0")) - {""}


BOARD_MAIN = "panda/board/main.c"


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
  return (path in ("prebuilt", "prebuilt.json", "openpilot/selfdrive/pandad/pandad") or path.startswith("panda/board/obj/") or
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


def export(repo, base, tip, output):
  base, tip = revision(repo, base), revision(repo, tip)
  paths = {p for p in changed(repo, base, tip) if not generated(p)}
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
  name = git(repo, "show", "-s", "--format=%s", tip).decode().strip()
  metadata = {"id": output.name, "name": name[:96], "version": "0.1.0", "description": name[:600], "base": base, "revision": tip,
              "author": git(repo, "show", "-s", "--format=%an", tip).decode().strip(), "deleted": deleted}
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
  return {"module": output.name, "files": len(files), "deleted": deleted, "base": base, "revision": tip}


def compose(repo, modules, target, output):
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
      patch = index("module", "diff", "--no-ext-diff", "--no-textconv", "--cached", "--binary", "--full-index", base, "--")
      status, reasons = compatibility(paths, changed(repo, base, target))
      try:
        index("combined", "apply", "--cached", "--3way", "--whitespace=nowarn", "-", data=patch)
      except subprocess.CalledProcessError as e:
        raise ValueError(f"Module conflict in {directory.name}: {e.stderr.decode(errors='replace')[:1024]}") from e
      reports.append({"module": directory.name, "status": status, "changes": reasons[:30]})
    merged = index("combined", "diff", "--no-ext-diff", "--no-textconv", "--cached", "--binary", "--full-index", target, "--")
    if output is not None:
      with output.open("xb") as file:
        file.write(merged)
    return {"target": target, "modules": reports, "patchBytes": len(merged)}


def firmware_receipts(repo, directory, profiles):
  """Build from a local developer checkout. Never run module build scripts."""
  import io
  import shutil
  import tarfile
  from openpilot.starpilot.software.zerog_native import DBC, build_panda, supported, valid_profile
  base = revision(repo, "HEAD")
  manifest = json.loads((directory / "module.json").read_bytes())
  if manifest["base"] != base or not profiles or not all(valid_profile(name) for name in profiles):
    raise ValueError("Check out the module's exact StarPilot base and specify supported Panda profiles")
  with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp)
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", base, "--", DBC, "panda", "upstream-sync.json"))) as archive:
      archive.extractall(work, filter="data")
    shutil.rmtree(work / "panda/board/obj")
    files = directory / "files"
    for path in files.rglob("*"):
      name = path.relative_to(files).as_posix()
      if path.is_symlink():
        raise ValueError("Unsupported link in module")
      if not path.is_file() or name.startswith("pictures/"):
        continue
      if not supported(name, True):
        raise ValueError(f"Unsupported native source file {name}")
      if name == BOARD_MAIN:
        check_board_startup((work / name).read_bytes(), path.read_bytes())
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
  build = commands.add_parser("compose")
  build.add_argument("target")
  build.add_argument("modules", nargs="+", type=Path)
  build.add_argument("--output", type=Path)
  firmware = commands.add_parser("firmware")
  firmware.add_argument("module", type=Path)
  firmware.add_argument("profiles", nargs="+")
  args = parser.parse_args()
  try:
    if args.action == "export":
      result = export(args.repo, args.base, args.revision, args.output)
    elif args.action == "firmware":
      result = firmware_receipts(args.repo, args.module, args.profiles)
    else:
      result = compose(args.repo, args.modules, args.target, args.output)
    print(json.dumps(result, indent=2))
  except (ValueError, KeyError, OSError, subprocess.SubprocessError) as e:
    parser.error(str(e))


if __name__ == "__main__":
  main()
