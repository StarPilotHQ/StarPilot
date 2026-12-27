"""Public ZeroG catalogs. Fetch immutable files, never execute repository code."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
import wave

from openpilot.starpilot.software import zerog_compat as compat
from openpilot.starpilot.zerog import MAX_STATE, ROOT, read_state

SLUG = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}"
REV = r"[0-9a-f]{40}"
LIMITS = {"vehicle.json": 1024, "theme.json": 16384, "engage.wav": 300000, "sticker.png": 800000}
LOCK = threading.Lock()


class Invalid(ValueError):
  pass


def require(ok, message="Invalid ZeroG package"):
  if not ok:
    raise Invalid(message)


def digest(data):
  return hashlib.sha256(data).hexdigest()


def encode(value):
  return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()


def decode(raw):
  def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "Duplicate JSON field")
    return result
  value = json.loads(raw.decode(), object_pairs_hook=unique)
  require(type(value) is dict, "Expected a JSON object")
  return value


def label(value, maximum=96):
  require(isinstance(value, str) and 0 < len(value.strip()) <= len(value) <= maximum and value.isprintable(), "Invalid catalog text")
  return value


def source_ref(host, ref):
  ref = label(ref, 240).strip()
  branch = ""
  if ref.startswith("https://"):
    parsed = urlsplit(ref)
    require(parsed.netloc in ("github.com", "gitlab.com") and not parsed.query and not parsed.fragment, "Use a public GitHub or GitLab URL")
    host = parsed.netloc.split(".")[0]
    project, _, branch = parsed.path.strip("/").partition("/tree/" if host == "github" else "/-/tree/")
    project = project.removesuffix(".git")
  elif "@" in ref:
    project, branch = ref.split("@", 1)
  else:
    owner, _, branch = ref.partition("/")
    project = owner + "/ZeroG"
  require(not project.lower().endswith(".git") and host in ("github", "gitlab") and 2 <= len(project.split("/")) <= (2 if host == "github" else 6) and
          all(re.fullmatch(SLUG, part) for part in project.split("/")), "Use username/branch or owner/repo@branch")
  require(not branch or all(re.fullmatch(SLUG, part) for part in branch.split("/")), "Invalid branch")
  return host, project, branch


class NoRedirect(HTTPRedirectHandler):
  def redirect_request(self, *args, **kwargs):
    return None


def download(url, limit, allowed, deadline):
  req = Request(url, headers={"User-Agent": "StarPilot-ZeroG/1"})
  try:
    with build_opener(NoRedirect).open(req, timeout=6) as response:
      output = bytearray()
      while True:
        require(time.monotonic() < deadline and allowed(), "Download stopped. Check parked state and sign-in.")
        chunk = response.read(min(65536, limit + 1 - len(output)))
        if not chunk:
          return bytes(output)
        output.extend(chunk)
        require(len(output) <= limit, "Download exceeds its size limit")
  except HTTPError as e:
    raise Invalid(f"Repository returned HTTP {e.code}. Check the public repo, branch and zerog.json.") from None
  except (OSError, URLError) as e:
    raise Invalid("Could not reach the repository. Check the connection.") from e


def raw_url(source, path):
  repo, commit = source["project"], source["commit"]
  if source["host"] == "github":
    return f"https://raw.githubusercontent.com/{repo}/{commit}/{path}"
  return f"https://gitlab.com/{repo}/-/raw/{commit}/{path}"


def package(source, item):
  module = item["id"]
  require(re.fullmatch(SLUG, module) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", label(item["version"], 48)))
  files = item["files"]
  deleted = item.get("deleted", [])
  require(isinstance(deleted, list) and len(deleted) <= 256 and (not deleted or item.get("base")))
  requires = item.get("requires", {})
  require(type(requires) is dict and len(requires) <= 64 and all(re.fullmatch(REV, h) for h in requires.values()))
  for key in [*deleted, *requires]:
    require(all(re.fullmatch(SLUG, part) for part in label(key, 240).split("/")), "Invalid dependency path")
  require(isinstance(files, list) and 1 <= len(files) + len(deleted) <= 256)
  paths = set()
  for f in files:
    path = label(f["path"], 240)
    require(all(re.fullmatch(SLUG, p) for p in path.split("/")) and path not in paths, "Invalid or duplicate file path")
    paths.add(path)
    require(re.fullmatch(r"[a-f0-9]{64}", f["sha256"]) and type(f["size"]) is int and 0 <= f["size"] <= LIMITS.get(path, 64 << 20))
  vehicles = item.get("vehicles", [])
  pictures = item.get("pictures", [])
  require(isinstance(vehicles, list) and len(vehicles) <= 256 and isinstance(pictures, list) and len(pictures) <= 6)
  require(all(pic in paths and pic.endswith((".jpg", ".png")) and (pic == "sticker.png" or pic.startswith("pictures/")) for pic in pictures))
  payload = paths - set(pictures) | (paths & {"sticker.png"})
  require((payload or deleted) and not paths.intersection(deleted), "Invalid package content")
  base = item.get("base", "")
  if payload == {"vehicle.json"} and not base:
    kind, changes = "Vehicle", ["Manual selection · Dashcam Mode only"]
  elif payload <= LIMITS.keys() - {"vehicle.json"} and not base:
    require("sticker.png" not in payload or "theme.json" in payload)
    changes = [title for file, title in (("theme.json", "Onroad theme"), ("engage.wav", "Engage sound")) if file in paths]
    kind = "Bundle" if len(changes) == 2 else "Theme" if "theme.json" in paths else "Sound"
  else:
    require(re.fullmatch(REV, base), "Source modules require a full StarPilot base commit")
    changes = ["Track changes only. No code installed."]
    kind = "Source"
  host = source["host"]
  prefix = "tree" if host == "github" else "-/tree"
  url = f'https://{host}.com/{source["project"]}/{prefix}/{source["commit"]}/modules/{module}'
  return {"id": module, "name": label(item["name"]), "author": label(item["author"]), "description": label(item["description"], 600),
          "vehicles": [label(v) for v in vehicles], "version": item["version"], "notes": label(item["notes"], 1200) if item.get("notes") else "",
          "deleted": deleted, "requires": requires,
          "changes": changes, "files": files, "kind": kind, "url": url, "size": sum(f["size"] for f in files), "base": base,
          "pictures": [raw_url(source, f"modules/{module}/files/{pic}") for pic in pictures]}


def with_previews(source, get):
  from PIL import Image
  remaining = 6 * 1024 * 1024
  for p in source["packages"]:
    previews = []
    for link in p["pictures"]:
      file = next(f for f in p["files"] if link.endswith("/files/" + f["path"]))
      require(file["size"] <= min(remaining, 1024 * 1024), "Catalog preview budget exceeded")
      remaining -= file["size"]
      raw = get(link, file["size"])
      require(len(raw) == file["size"] and digest(raw) == file["sha256"], "Preview integrity check failed")
      with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG"]) as image:
        require(image.width * image.height <= 3000000 and not getattr(image, "is_animated", False))
        image.thumbnail((600, 320))
        buf = io.BytesIO()
        image.save(buf, format="WEBP", quality=82)
        previews.append("data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode())
    p["pictures"] = previews
  return source


def resolve_source(host, project, branch, get):
  github = host == "github"
  api = f"https://api.github.com/repos/{project}" if github else f"https://gitlab.com/api/v4/projects/{quote(project, safe='')}"
  if not branch:
    branch = label(decode(get(api, 65536))["default_branch"])
    source_ref(host, f"{project}@{branch}")
  ref = quote(branch, safe="")
  data = decode(get(f"{api}/branches/{ref}" if github else f"{api}/repository/branches/{ref}", 131072))
  commit = data["commit"]["sha" if github else "id"]
  require(re.fullmatch(REV, commit))
  return {"host": host, "project": project, "branch": branch, "commit": commit, "id": digest(encode([host, project, branch]))[:20]}


def catalog(host, project, branch, get, *, approval=None):
  source = resolve_source(host, project, branch, get)
  if approval is not None:
    confirm_owner(approval, source)
  index = decode(get(raw_url(source, "zerog.json"), 256 * 1024))
  modules = index["modules"]
  require(index["format"] == 1 and type(modules) is list and 1 <= len(modules) <= 64, "Invalid ZeroG catalog")
  source["name"] = label(index["name"])
  source["packages"] = [package(source, item) for item in modules]
  require(len({p["id"] for p in source["packages"]}) == len(modules), "Duplicate module ID")
  return with_previews(source, get)


def save(path, raw, allowed):
  with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
    try:
      tmp.write(raw)
      tmp.flush()
      os.fsync(tmp.fileno())
      require(allowed(), "Park and sign in again before making changes.")
      os.replace(tmp.name, path)
    finally:
      Path(tmp.name).unlink(missing_ok=True)


def validate_asset(name, raw, path, allowed):
  if name == "vehicle.json":
    value = decode(raw)
    require(set(value) == {"make", "model", "year", "mode"} and value["mode"] == "dashcam" and
            type(value["year"]) is int and 1900 <= value["year"] <= 2100, "Only dashcam vehicle registrations are supported")
    for field in ("make", "model"):
      require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .-]{0,38}", value[field]))
    return value
  if name == "theme.json":
    from openpilot.starpilot.ui.onroad_customization import default_document, validate_document
    value = decode(raw)
    require(value and value.keys() <= {"palette", "roadColors", "widgetColors"}, "Unsupported theme fields")
    validate_document({**default_document(), **value})
    return value
  if name == "engage.wav":
    with wave.open(io.BytesIO(raw)) as wav:
      count = wav.getnframes()
      require(wav.getparams()[:3] == (1, 2, 48000) and 1 <= count <= 144000 and len(wav.readframes(count)) == count * 2,
              "Expected a mono 48 kHz PCM16 engage clip up to 3 seconds")
  elif name == "sticker.png":
    from PIL import Image
    with Image.open(io.BytesIO(raw), formats=["PNG"]) as image:
      require(image.size == (768, 256) and image.mode == "RGBA" and not getattr(image, "is_animated", False), "Expected a 768 × 256 RGBA sticker")
      image.load()
      normalized = io.BytesIO()
      image.copy().save(normalized, format="PNG")
      raw = normalized.getvalue()
  else:
    raise Invalid("Source modules need a separately qualified build.")
  sha = digest(raw)
  save(path / (sha + Path(name).suffix), raw, allowed)
  return sha


def lookup(rows, key, source=None):
  for row in rows:
    if row["id"] == key and (source is None or row["source"] == source):
      return row
  raise Invalid("Package or source changed. Reload ZeroG.")


def resolve(installed):
  result = {}
  for item in installed:
    if item["enabled"]:
      require(not result.keys() & item["assets"].keys(), "An enabled module already uses this theme or engage sound. Disable it first.")
      result.update(item["assets"])
      if "vehicle.json" in item["assets"]:
        result["vehicle.json"] = dict(item["assets"]["vehicle.json"], platform="ZEROG_" + digest(encode(
          [item["source"], item["id"], item["assets"]["vehicle.json"]]))[:24])
  return result


def load_catalog(root, sha):
  if sha == "default":
    return decode(Path(__file__).with_name("zerog_default.json").read_bytes())
  require(re.fullmatch("[0-9a-f]{64}", sha))
  raw = (root / (sha + ".json")).read_bytes()
  require(digest(raw) == sha, "Corrupt ZeroG catalog")
  return decode(raw)


def confirm_owner(payload, source, module="", commit=""):
  key = f'{source["host"]}.com/{source["project"]}@{commit or source["commit"]}#{module}'
  require(payload.get("trust") == key, "Confirm you trust the repository owner and this revision.")


def check_inputs(item):
  if item["kind"] == "Source" or item.get("requires"):
    try:
      reason, paths = compat.dependencies(item, compat.local_reader(compat.REPO), "HEAD")
    except (OSError, subprocess.SubprocessError):
      raise Invalid("Couldn't check the installed StarPilot version.") from None
    require(not reason, f'{reason}. Review this module against your installed StarPilot version. {" ".join(paths[:1])}')


def clean(root, state):
  retained = set(state["sources"]) | {v for i in state["installed"] for v in i["assets"].values() if type(v) is str}
  for file in root.iterdir():
    if re.fullmatch(r"[0-9a-f]{64}\.(json|wav|png)", file.name) and file.stem not in retained:
      file.unlink(missing_ok=True)


def manage(payload, allowed, vehicle, root=ROOT, fetch=download, selection=None):
  require(LOCK.acquire(blocking=False), "ZeroG is busy. Try again shortly.")
  cleanup = False
  try:
    state = read_state(root)
    if not (root / "state.json").exists():
      state["sources"] = ["default"]
    sources = [load_catalog(root, sha) for sha in state["sources"]]
    catalogs = {s["id"]: sha for s, sha in zip(sources, state["sources"], strict=True)}
    installed = state["installed"]
    message = ""
    old_vehicle = state["active"].get("vehicle.json")
    if payload is not None:
      require(allowed(), "Park before managing ZeroG.")
      require(payload["revision"] == digest(encode(state)), "Catalog changed. Reload ZeroG.")
      root.mkdir(parents=True, mode=0o700, exist_ok=True)
      require(not root.is_symlink())
      cleanup = True
      deadline = time.monotonic() + 35

      def get(url, limit):
        require(time.monotonic() < deadline and allowed(), "Request expired or no longer parked.")
        return fetch(url, limit, allowed, deadline)

      action = payload["action"]
      if action in ("inspect", "add", "refresh"):
        if action != "refresh":
          spec = source_ref(payload["host"], payload["ref"])
        else:
          old = lookup(sources, payload["source"])
          spec = old["host"], old["project"], old["branch"]
        if action == "inspect":
          return {"source": resolve_source(*spec, get)}
        updated = catalog(*spec, get, approval=payload if action == "add" else None)
        sources = [s for s in sources if s["id"] != updated["id"]] + [updated]
        require(len(sources) <= 12, "Remove a source before adding another.")
        raw = encode(updated)
        require(len(raw) <= 512 * 1024, "Catalog too large")
        catalogs[updated["id"]] = digest(raw)
        save(root / (digest(raw) + ".json"), raw, allowed)
        message = f'{updated["name"]} · {len(updated["packages"])} packages'
      elif action == "disableBlocked":
        report = compat.blocked(root, state)
        require(report and report["target"] == payload.get("target"), "This update changed. Check for updates again.")
        for conflict in report["conflicts"]:
          lookup(installed, conflict["id"], conflict["source"])["enabled"] = False
        message = "Incompatible modules disabled. Retry your update in Software."
      elif action == "reset":
        for item in installed:
          item["enabled"] = False
        message = "All modules disabled."
      else:
        source = lookup(sources, payload["source"])
        sid = source["id"]
        if action == "remove":
          require(not any(i["source"] == sid for i in installed), "Uninstall this source’s modules first.")
          sources.remove(source)
        elif action in ("install", "track"):
          p = lookup(source["packages"], payload["id"])
          require((p["kind"] == "Source") == (action == "track"), "Source packages can only be tracked.")
          confirm_owner(payload, source, p["id"])
          check_inputs(p)
          require(not p["vehicles"] or vehicle() in p["vehicles"], "This package needs a matching vehicle.")
          old_item = next((i for i in installed if (i["source"], i["id"]) == (sid, p["id"])), None)
          assets = {}
          if old_item:
            require(old_item["version"] != p["version"], "The publisher must change the version to update this package.")
            require((old_item["kind"] == "Source") == (p["kind"] == "Source"), "Module type changed. Review and uninstall the old copy first.")
          for f in p["files"] if action == "install" else []:
            path = f["path"]
            if path.startswith("pictures/"):
              continue
            require(path in LIMITS)
            raw = get(raw_url(source, f'modules/{p["id"]}/files/{path}'), f["size"])
            require(len(raw) == f["size"] and digest(raw) == f["sha256"], "Package integrity check failed")
            assets[path] = validate_asset(path, raw, root, allowed)
          if old_item:
            installed.remove(old_item)
          require(len(installed) < 32)
          installed.append(dict(p, api=1, pictures=[], source=sid, repo=source["name"], commit=source["commit"], assets=assets,
                                enabled=old_item["enabled"] if old_item else True))
          message = f'{p["name"]} installed.' if action == "install" else "Tracking source compatibility. No source installed."
        else:
          item = lookup(installed, payload["id"], sid)
          if action == "uninstall":
            installed.remove(item)
          else:
            require(action in ("enable", "disable"))
            require(action != "enable" or not item["vehicles"] or vehicle() in item["vehicles"], "Vehicle mismatch.")
            if action == "enable":
              confirm_owner(payload, source, item["id"], item["commit"])
              check_inputs(item)
            item["enabled"] = action == "enable"
      state["sources"] = [catalogs[s["id"]] for s in sources]
      state["active"] = resolve(installed)
      raw = encode(state)
      require(len(raw) <= MAX_STATE, "ZeroG storage limit reached")
      with compat.exclusive(Invalid):
        if action == "disableBlocked":
          require(compat.blocked(root, read_state(root)) == report, "Update changed. Check again.")
        if old_vehicle and state["active"].get("vehicle.json") != old_vehicle and selection is not None:
          selected = selection()
          require(selected.readable and selected.valid and selected.platform != old_vehicle["platform"],
                  "Switch to Auto in Vehicle Settings before changing this port.")
        save(root / "state.json", raw, allowed)
    pictures = {(s["id"], p["id"], p["version"]): p["pictures"] for s in sources for p in s["packages"]}
    current = [{k: v for k, v in i.items() if k != "assets"} for i in installed]
    for item in current:
      item["pictures"] = pictures.get((item["source"], item["id"], item["version"]), [])
    return {"revision": digest(encode(state)), "sources": sources, "installed": current,
            "blocked": compat.blocked(root, state), "vehicle": vehicle(), "parked": allowed(), "message": message}
  except (wave.Error, EOFError) as e:
    raise Invalid("Invalid audio file") from e
  finally:
    try:
      if cleanup:
        clean(root, read_state(root))
    except (OSError, TypeError, ValueError, KeyError):
      pass
    finally:
      LOCK.release()
