"""ZeroG catalogs. Only locally approved native ports may run."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
import wave

from openpilot.starpilot.galaxy import zerog_featured as featured, zerog_history as history, zerog_store as store, zerog_trust as trust
from openpilot.starpilot.software import zerog_compat as compat, zerog_plan as plan
from openpilot.starpilot.software import zerog_native as native, zerog_policy as policy
from openpilot.starpilot.ui.brand import DISPLAY_VERSION
from openpilot.starpilot.zerog import MAX_STATE, ROOT, read_state, safe_mode, sync_dir

SLUG = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}"
REV = r"[0-9a-f]{40}"
MODEL_REPOSITORY = re.compile(r"https://(?:huggingface[.]co|raw[.]githubusercontent[.]com)(?:/[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}){2,10}")
LIMITS = {"vehicle.json": 1024, "theme.json": 16384, "engage.wav": 300000, "sticker.png": 800000, "models.json": 1024}
LOCK = threading.Lock()


class Invalid(ValueError):
  pass


class NotFound(Invalid):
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
  require(not re.search(r"(?:^|[/@])(?:github_pat_|gh[pousr]_|glpat-)[a-zA-Z0-9_-]{12,}", ref), "Use the private token field for access tokens.")
  branch = ""
  if ref.startswith("https://"):
    parsed = urlsplit(ref)
    require(parsed.netloc in ("github.com", "gitlab.com") and not parsed.query and not parsed.fragment, "Use a GitHub or GitLab URL without credentials")
    host = parsed.netloc.split(".")[0]
    project, _, branch = parsed.path.strip("/").partition("/tree/" if host == "github" else "/-/tree/")
    project = project.removesuffix(".git")
  elif "@" in ref:
    project, branch = ref.split("@", 1)
  elif ref.count("/") == 1 or (host == "gitlab" and "/" in ref):
    project = ref.removesuffix(".git")
  else:
    owner, _, branch = ref.partition("/")
    project = owner + "/ZeroG"
  require(not project.lower().endswith(".git") and host in ("github", "gitlab") and 2 <= len(project.split("/")) <= (2 if host == "github" else 6) and
          all(re.fullmatch(SLUG, part) for part in project.split("/")), "Use a username, owner/repo or owner/repo@branch")
  require(not branch or all(re.fullmatch(SLUG, part) for part in branch.split("/")), "Invalid branch")
  return host, project, branch


class NoRedirect(HTTPRedirectHandler):
  def redirect_request(self, *args, **kwargs):
    return None


def download(url, limit, allowed, deadline, *, headers=None, connection=None):
  connection = connection or policy.Connection()
  require(connection.allowed(), policy.CONNECTION)
  req = Request(url, headers={"User-Agent": "StarPilot-ZeroG/1", **(headers or {})})
  try:
    with build_opener(NoRedirect).open(req, timeout=6) as response:
      output = bytearray()
      while True:
        require(time.monotonic() < deadline and allowed(), "Download stopped. Check parked state and sign-in.")
        require(connection.allowed(), policy.CONNECTION)
        chunk = response.read(min(65536, limit + 1 - len(output)))
        if not chunk:
          return bytes(output)
        output.extend(chunk)
        require(len(output) <= limit, "Download exceeds its size limit")
  except HTTPError as e:
    if headers:
      raise Invalid(f"Private repository returned HTTP {e.code}. Check the repo, branch, token access and zerog.json.") from None
    error = NotFound if e.code == 404 else Invalid
    raise error(f"Repository returned HTTP {e.code}. Check the repo, branch and zerog.json.") from None
  except (OSError, URLError) as e:
    raise Invalid("Could not reach the repository. Check the connection.") from e


def repo_api(host, project):
  return f"https://api.github.com/repos/{project}" if host == "github" else f"https://gitlab.com/api/v4/projects/{quote(project, safe='')}"


def private_request(host, project, token, url):
  # Keep the token on the selected provider's API, never a raw host, redirect or model URL.
  require(type(token) is str and re.fullmatch(r"[A-Za-z0-9._~+/=-]{12,512}", token), "Check the access token.")
  require(source_ref(host, project + "@main") == (host, project, "main"), "Invalid private repository")
  require(not token.startswith("glpat-" if host == "github" else ("github_pat_", "ghp_")), "Check the token provider.")
  api = repo_api(host, project)
  github = host == "github"
  headers = {"Authorization": f"Bearer {token}"} if github else {"PRIVATE-TOKEN": token}
  branch = api + ("/branches/" if github else "/repository/branches/")
  if url == api or (url.startswith(branch) and re.fullmatch(r"[A-Za-z0-9_.-]+(?:%2F[A-Za-z0-9_.-]+)*", url[len(branch):])):
    return url, headers
  prefix = raw_base(host, project)
  commit, _, path = url.removeprefix(prefix).partition("/")
  require(url.startswith(prefix) and re.fullmatch(REV, commit) and
          (path == "zerog.json" or (path.startswith("modules/") and all(re.fullmatch(SLUG, p) for p in path.split("/")))),
          "Refusing a private download outside this repository")
  if github:
    headers["Accept"] = "application/vnd.github.raw+json"
    return f"{api}/contents/{path}?ref={commit}", headers
  return f"{api}/repository/files/{quote(path, safe='')}/raw?ref={commit}", headers


def raw_base(host, project):
  if host == "github":
    return f"https://raw.githubusercontent.com/{project}/"
  return f"https://gitlab.com/{project}/-/raw/"


def raw_url(source, path):
  if source["host"] == "local":
    return f'local://{source["commit"]}/{path}'
  return raw_base(source["host"], source["project"]) + source["commit"] + "/" + path


def valid_setting(row, value):
  if row["type"] in ("text", "secret"):
    return type(value) is str and value.isprintable() and len(value) <= (1024 if row["type"] == "secret" else 192)
  if row["type"] == "toggle":
    return type(value) is bool
  if row["type"] == "select":
    return isinstance(value, str) and value in row["choices"]
  return type(value) is int and row["min"] <= value <= row["max"] and (value - row["min"]) % row["step"] == 0


def settings_schema(rows):
  require(type(rows) is list and len(rows) <= 24, "Invalid module settings")
  keys = set()
  for row in rows:
    require(type(row) is dict and row.get("type") in ("toggle", "select", "slider", "text", "secret"), "Unknown module setting type")
    key = label(row["id"], 48)
    require(re.fullmatch("[a-zA-Z][a-zA-Z0-9_]*", key) and key not in keys, "Invalid or duplicate module setting")
    keys.add(key)
    label(row["label"], 80)
    if "description" in row:
      label(row["description"], 240)
    fields = {"id", "type", "label", "description", "default"}
    if row["type"] == "select":
      fields.add("choices")
      choices = row["choices"]
      require(type(choices) is list and 2 <= len(choices) <= 16 and len({label(v, 64) for v in choices}) == len(choices), "Invalid choices")
    elif row["type"] == "slider":
      fields.update(("min", "max", "step"))
      require(all(type(row[k]) is int and abs(row[k]) <= 1000000 for k in ("min", "max", "step")) and
              row["step"] > 0 and row["max"] > row["min"] and (row["max"] - row["min"]) % row["step"] == 0, "Invalid slider limits")
    if row["type"] == "secret":
      require(row.get("default") == "", "Private fields need an empty default")
    require(row.keys() <= fields and valid_setting(row, row["default"]), "Invalid module setting or default")
  return rows


def module_rows(item):
  rows = item.get("settings", [])
  style = item.get("starboard") or item.get("port", {}).get("extension", {}).get("style")
  if style:
    from openpilot.starpilot.galaxy import starboard
    return [*rows, *starboard.rows(style)]
  if "sticker.png" in item["assets"]:
    return [*rows, {"id": "showSticker", "label": "Show sticker", "type": "toggle", "default": True,
                    "description": "Keep the theme colors when the sticker is off."}]
  return rows


def module_values(item, previous):
  old = {row["id"]: row["type"] for row in module_rows(previous)} if previous else {}
  saved = (previous or {}).get("settingValues", {})
  result = {}
  for row in module_rows(item):
    key = row["id"]
    if row["type"] == "secret":
      continue
    value = saved.get(key)
    result[key] = value if old.get(key) == row["type"] and valid_setting(row, value) else row["default"]
  return result


def package(source, item):
  module = item["id"]
  require(re.fullmatch(SLUG, module) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", label(item["version"], 48)))
  prerelease = "-" in item["version"] or source.get("branch") == "beta"
  channel = item.get("channel", "beta" if prerelease else "stable")
  experimental = item.get("experimental", False)
  require(channel in ("stable", "beta") and (not prerelease or channel == "beta"), "Invalid release channel")
  require(type(experimental) is bool, "Experimental must be true or false")
  files = item["files"]
  deleted = item.get("deleted", [])
  require(isinstance(deleted, list) and len(deleted) <= 256 and (not deleted or item.get("base")))
  requires = item.get("requires", {})
  require(type(requires) is dict and len(requires) <= 256 and all(re.fullmatch(REV, h) for h in requires.values()))
  for key in [*deleted, *requires]:
    require(all(re.fullmatch(SLUG, part) for part in label(key, 240).split("/")), "Invalid dependency path")
  require(isinstance(files, list) and 1 <= len(files) + len(deleted) <= 256)
  paths = set()
  for f in files:
    path = label(f["path"], 240)
    require(all(re.fullmatch(SLUG, p) for p in path.split("/")) and path not in paths, "Invalid or duplicate file path")
    paths.add(path)
    require(re.fullmatch(r"[a-f0-9]{64}", f["sha256"]) and type(f["size"]) is int and 0 <= f["size"] <= LIMITS.get(path, 64 << 20))
  depends = item.get("depends", {})
  conflicts = item.get("conflicts", [])
  require(type(depends) is dict and type(conflicts) is list and len(depends) + len(conflicts) <= 24 and
          all(type(k) is str and re.fullmatch(SLUG, k) and k != module for k in [*depends, *conflicts]) and
          all(type(v) is str and len(v) <= 48 and re.fullmatch(plan.REQUIREMENT, v) for v in depends.values()) and
          len(set(conflicts)) == len(conflicts) and not depends.keys() & set(conflicts), "Invalid package dependencies or conflicts")
  try:
    optional = plan.validate_optional(item, SLUG)
  except ValueError as exc:
    raise Invalid(str(exc)) from exc
  tested = item.get("testedOn", [])
  require(type(tested) is list and len(tested) <= 32 and
          all(type(v) is str and len(v) <= 24 and re.fullmatch(r"[1-9][0-9]*[.][0-9]+[.][0-9]+", v) for v in tested) and
          len(set(tested)) == len(tested), "testedOn must list unique StarPilot releases, such as 7.1.5")
  vehicles = item.get("vehicles", [])
  pictures = item.get("pictures", [])
  require(isinstance(vehicles, list) and len(vehicles) <= 256 and isinstance(pictures, list) and len(pictures) <= 6)
  require(all(pic in paths and pic.endswith((".jpg", ".png")) and (pic == "sticker.png" or pic.startswith("pictures/")) for pic in pictures))
  require("requiredProvider" not in item or item["requiredProvider"] == "konik", "Unsupported cloud provider requirement")
  settings = settings_schema(item.get("settings", []))
  if any(row["type"] == "secret" for row in settings):
    require(item.get("port", {}).get("extension", {}).get("service"), "Private fields require a managed service")
  require("sticker.png" not in paths or all(row["id"] != "showSticker" for row in settings), "showSticker is built in")
  payload = paths - set(pictures) | (paths & {"sticker.png"})
  require((payload or deleted) and not paths.intersection(deleted), "Invalid package content")
  base = item.get("base", "")
  if payload == {"vehicle.json"} and not base:
    kind, changes = "Vehicle", ["Manual selection · Dashcam Mode only"]
  elif payload == {"models.json"} and not base:
    require(experimental, "Driving models must be marked experimental")
    kind, changes = "Models", ["Adds driving models from the author’s repository. Models run as code.",
                               "The author can add models without a new package version"]
  elif payload <= LIMITS.keys() - {"vehicle.json", "models.json"} and not base:
    require("sticker.png" not in payload or "theme.json" in payload)
    changes = [title for file, title in (("theme.json", "Onroad theme"), ("engage.wav", "Engage sound")) if file in paths]
    kind = "Bundle" if len(changes) == 2 else "Theme" if "theme.json" in paths else "Sound"
  else:
    plugin = isinstance(item.get("port"), dict) and ("radar" in item["port"] or "hooks" in item["port"] or "extension" in item["port"])
    if plugin and not base and not ("radar" in item["port"] or "hooks" in item["port"]):
      require(all(p.startswith("extension/") for p in payload), "Pin native changes to a StarPilot release")
    require((plugin and not base) or re.fullmatch(REV, base), "Source modules require a full StarPilot base commit")
    changes = ["Track changes only. No code installed."]
    kind = "Source"
  if "starboard" in item:
    from openpilot.starpilot.galaxy import starboard
    require(kind == "Theme" and payload == {"theme.json"} and len(encode(item["starboard"])) <= 32768,
            "StarBoard requires a standalone theme and up to 32 KB of styles")
    try:
      board = starboard.validate(item["starboard"])
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
      raise Invalid("Invalid StarBoard style") from exc
    settings_schema([*settings, *starboard.rows(board)])
    changes = ["StarBoard", f'{len(board["styles"])} styles', "Panels, road and widgets"]
  if "port" in item:
    require(kind == "Source" and experimental and not deleted, "External ports require experimental source without deletions")
    try:
      native.validate_port(item)
    except ValueError as e:
      raise Invalid(str(e)) from e
    kind = "Port"
    changes = ["External vehicle software", "Restart required",
               "Build and install Panda firmware" if item["port"]["firmware"] else "Uses StarPilot Panda firmware"]
    if ext := item["port"].get("extension"):
      if not (item["port"].get("system") or item["port"].get("platforms")):
        changes = ["Extension · restart required"]
      changes.extend("Library · " + pin["source"] + " " + pin["version"] for pin in ext.get("imports", {}).values())
      changes.extend("Binds " + key for key in ext.get("bindings", {}))
      changes.extend(f"Background worker · {key} ({cfg['mode']})" for key, cfg in ext.get("workers", {}).items())
      if "style" in ext:
        from openpilot.starpilot.galaxy import starboard
        settings_schema([*settings, *starboard.rows(ext["style"])])
    if item["port"].get("hooks"):
      changes[0] = "Runs Python inside StarPilot and can change driving behavior"
      changes.extend(sorted(item["port"]["targets"]))
    if item["port"].get("radar"):
      changes[0] = "External radar decoder for vehicles without active factory radar"
      changes.append("Radar tracks can affect braking and acceleration")
    if item["port"].get("system"):
      changes[0] = "Complete StarPilot system build"
      if mode := item["port"].get("safetyMode"):
        changes.append("Registers a new Panda safety mode: " + mode)
      if native.zerog_system.MODULE_API in payload:
        changes.append("Handles local Galaxy requests while parked")
      changes.append("Can change startup, services, settings and driving behavior for every vehicle")
    if any(native.controller(path) for path in payload):
      changes.append("Replaces shared driving code for all vehicles")
    if native.BOARD_MAIN in payload:
      changes.append("Changes Panda board initialization or bus selection" if item["port"].get("system") else "Changes Panda board startup")
    if item["port"]["dashcam"]:
      changes.append("Dashcam Mode only")
  changes.extend(f"Requires {name} {version}" for name, version in depends.items())
  changes.extend(f"Conflicts with {name}" for name in conflicts)
  host = source["host"]
  prefix = "tree" if host == "github" else "-/tree"
  url = f'https://{host}.com/{source["project"]}/{prefix}/{source["commit"]}/modules/{module}'
  if host == "local":
    url = ""
  return {"manifest": digest(encode(item)), "id": module, "name": label(item["name"]), "author": label(item["author"]),
          "description": label(item["description"], 600),
          "vehicles": [label(v) for v in vehicles], "version": item["version"], "notes": label(item["notes"], 1200) if item.get("notes") else "",
          **({"depends": depends} if depends else {}), **({"conflicts": conflicts} if conflicts else {}),
          **({"optionalDepends": optional} if optional else {}),
          **({"testedOn": tested} if tested else {}),
          "channel": channel, "experimental": experimental, **({"settings": settings} if settings else {}),
          **({"requiredProvider": item["requiredProvider"]} if "requiredProvider" in item else {}),
          **({"starboard": item["starboard"]} if "starboard" in item else {}),
          **({"port": item["port"]} if "port" in item else {}),
          "deleted": deleted, "requires": requires,
          "changes": changes, "files": files, "kind": kind, "url": url, "size": sum(f["size"] for f in files), "base": base,
          "pictures": [raw_url(source, f"modules/{module}/files/{pic}") for pic in pictures]}


def with_previews(source, get):
  remaining = 6 * 1024 * 1024
  for p in source["packages"]:
    previews = []
    for link in p["pictures"]:
      file = next(f for f in p["files"] if link.endswith("/files/" + f["path"]))
      require(file["size"] <= min(remaining, 1024 * 1024), "Catalog preview budget exceeded")
      remaining -= file["size"]
      raw = get(link, file["size"])
      require(len(raw) == file["size"] and digest(raw) == file["sha256"], "Preview integrity check failed")
      from PIL import Image
      with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG"]) as image:
        require(image.width * image.height <= 3000000 and not getattr(image, "is_animated", False))
        image.thumbnail((600, 320))
        buf = io.BytesIO()
        image.save(buf, format="WEBP", quality=82)
        previews.append("data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode())
    p["pictures"] = previews
  return source


def default_branch(host, project, get):
  branch = label(decode(get(repo_api(host, project), 65536))["default_branch"])
  source_ref(host, f"{project}@{branch}")
  return branch


def public_ref(host, ref, get):
  host, project, branch = source_ref(host, ref)
  # Older Galaxy versions used owner/branch for owner/ZeroG. Only a missing public repo is ambiguous.
  if project == ref.strip() and not project.endswith("/ZeroG"):
    try:
      branch = default_branch(host, project, get)
    except NotFound:
      owner, branch = project.split("/", 1)
      project = owner + "/ZeroG"
  return host, project, branch


def resolve_source(host, project, branch, get):
  github = host == "github"
  api = repo_api(host, project)
  if not branch:
    branch = default_branch(host, project, get)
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
  return read_catalog(source, index, get)


def read_catalog(source, index, get):
  return with_previews(parse_catalog(source, index), get)


def parse_catalog(source, index):
  # Separate format groups keep the base listing usable by older clients.
  groups = index.get("editions", [])
  require(type(groups) is list and len(groups) <= 16, "Invalid catalog editions")
  packages = parse_group(source, index)
  unsupported = 0
  for group in groups:
    require(type(group) is dict and type(group.get("format")) is int and group["format"] > index["format"]
            and type(group.get("modules")) is list and 1 <= len(group["modules"]) <= 64, "Invalid catalog edition")
    if group["format"] > plan.FORMAT:
      unsupported += len(group["modules"])
      continue
    packages.extend(parse_group(source, group))
  require(len(packages) + unsupported <= 64 and len({p["id"] for p in packages}) == len(packages), "Duplicate or excessive module IDs")
  if unsupported:
    source["unsupported"] = unsupported
  source["name"] = label(index["name"])
  source["packages"] = packages
  return source


def parse_group(source, index):
  modules = index["modules"]
  require(type(index["format"]) is int and 1 <= index["format"] <= plan.FORMAT and type(modules) is list and 1 <= len(modules) <= 64,
          "Invalid ZeroG catalog")
  # Earlier clients must reject the catalog instead of silently ignoring a provider requirement.
  require(index["format"] >= 11 or not any(isinstance(m.get("port"), dict) and m["port"].get("radar") == 2 for m in modules),
          "Radar API 2 requires catalog format 11")
  require(index["format"] >= 10 or not any(isinstance(m.get("port"), dict) and "extension" in m["port"] for m in modules),
          "Extensions require catalog format 10")
  require(index["format"] >= 9 or not any(isinstance(m.get("port"), dict) and m["port"].get("hooks") == 2 for m in modules),
          "Hooks API 2 requires catalog format 9")
  require(index["format"] >= 8 or not any(isinstance(m.get("port"), dict) and "hooks" in m["port"] for m in modules),
          "Runtime hooks require catalog format 8")
  require(index["format"] >= 7 or not any(isinstance(m.get("port"), dict) and "radar" in m["port"] for m in modules),
          "Radar modules require catalog format 7")
  require(index["format"] >= 6 or not any(isinstance(m.get("port"), dict) and "safetyMode" in m["port"] for m in modules),
          "New safety modes need catalog format 6")
  require(index["format"] >= 5 or not any(isinstance(m.get("port"), dict) and "system" in m["port"] for m in modules),
          "System packages need catalog format 5")
  require(index["format"] >= 4 or not any("depends" in m or "conflicts" in m for m in modules), "Package relationships need catalog format 4")
  require(index["format"] >= 3 or not any("port" in m for m in modules), "External ports need catalog format 3")
  require(index["format"] >= 2 or not any("requiredProvider" in m for m in modules), "Cloud requirements need catalog format 2")
  packages = [package(source, item) for item in modules]
  require(index["format"] >= 12 or not any(plan.advanced(pkg) for pkg in packages), "These features require catalog format 12")
  require(index["format"] >= 14 or not any(plan.workers(pkg) for pkg in packages), "Background workers require catalog format 14")
  require(index["format"] >= 13 or not any(plan.head_pose(pkg) for pkg in packages),
          "Head pose requires catalog format 13")
  return packages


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
  if name == "models.json":
    value = decode(raw)
    require(value.keys() == {"repository"} and isinstance(value["repository"], str) and MODEL_REPOSITORY.fullmatch(value["repository"]),
            "Expected a public Hugging Face or GitHub model repository")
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


def check_packages(installed):
  enabled = [i for i in installed if i.get("enabled")]
  from openpilot.starpilot.software import zerog_extensions as extensions
  contributions = [(extensions.spec(i), i.get("settingValues", {})) for i in enabled]
  services = sum("service" in cfg and extensions.enabled(cfg["service"], values) for cfg, values in contributions)
  services += sum(extensions.enabled(worker, values) for cfg, values in contributions for worker in cfg.get("workers", {}).values())
  require(services <= 6, "Disable a background service first. Six services are already enabled.")
  views = [v for cfg, values in contributions for v in cfg.get("views", []) if extensions.enabled(v, values)]
  for surface, limit in (("road", 1), ("home", 3)):
    for side in ("left", "right"):
      count = sum(v["surface"] == surface and v.get("position", "left") == side for v in views)
      require(count <= limit, f"No {surface} space left on the {side}. Disable another widget first.")
  problems = compat.relationship_issues(installed)
  for item in installed:
    if reason := problems.get((item.get("source"), item.get("id"))):
      raise Invalid(f'{item["name"]} · {reason}')


def resolve(installed):
  check_packages(installed)
  result = {}
  boards = []
  for item in installed:
    if item["enabled"]:
      ext = item.get("port", {}).get("extension", {})
      if ext.get("models"):
        result.setdefault("models", []).append({"repository": ext["models"], "package": item["name"]})
      if ext.get("style"):
        boards.append(dict(item, starboard=ext["style"]))
      if "starboard" in item:
        boards.append(item)
        continue
      if "models.json" in item["assets"]:
        result.setdefault("models", []).append({**item["assets"]["models.json"], "package": item["name"]})
        continue
      require(not result.keys() & item["assets"].keys(), "An enabled module already uses this theme or engage sound. Disable it first.")
      result.update(item["assets"])
      if "sticker.png" in item["assets"] and not item.get("settingValues", {}).get("showSticker", True):
        result.pop("sticker.png", None)
      if "vehicle.json" in item["assets"]:
        result["vehicle.json"] = dict(item["assets"]["vehicle.json"], platform="ZEROG_" + digest(encode(
          [item["source"], item["id"], item["assets"]["vehicle.json"]]))[:24])
  if boards:
    from openpilot.starpilot.galaxy import starboard
    layers = starboard.layers(boards)
    result["starboard"] = [v for v in layers if "accent" not in v]
    for layer in layers:
      if "accent" in layer:
        result["starboardAccent"] = layer["accent"]
  return result


def load_catalog(root, sha):
  if sha == "default":
    sha = "default-" + trust.key("github", "firestar5683/ZeroG", "main")
  if sha.startswith("default-"):
    return decode(trust.DEFAULT.read_bytes())[sha[8:]]
  require(re.fullmatch("[0-9a-f]{64}", sha))
  raw = (root / (sha + ".json")).read_bytes()
  require(digest(raw) == sha, "Corrupt ZeroG catalog")
  return decode(raw)


def confirm_owner(payload, source, module="", commit=""):
  host = "local" if source["host"] == "local" else source["host"] + ".com"
  key = f'{host}/{source["project"]}@{commit or source["commit"]}#{module}'
  require(payload.get("trust") == key, "Confirm you trust the repository owner and this revision.")


def confirm_release(payload, item, local):
  if "port" in item:
    require(local, "External ports require a direct local Galaxy connection.")
    if item["port"].get("extension"):
      require(payload.get("extension") == item["manifest"], "Review and authorize this extension and its declared access.")
    if item["port"].get("hooks"):
      require(payload.get("hooks") == item["manifest"], "Review and authorize these exact runtime hooks.")
    if item["port"].get("system"):
      require(payload.get("system") == item["manifest"], "Review and authorize the complete system package.")
    require(payload.get("port") == item["manifest"], "Confirm this exact external port and its firmware changes.")
  if item.get("channel") == "beta":
    require(payload.get("beta") is True, "Confirm you want this beta release.")
  if item.get("experimental"):
    require(payload.get("experimental") is True, "Confirm you want this experimental package.")


def listing(source, bundled, entries):
  # Merge public listings with manual sources. Only exact package approvals carry trust.
  sid = source["id"]
  curated = bundled.get(sid)
  packages = {pkg["id"]: dict(pkg) for pkg in source["packages"]}
  if curated and curated is not source:
    for pkg in curated["packages"]:
      packages[pkg["id"]] = dict(pkg, commit=curated["commit"])
  for pkg in packages.values():
    pkg.setdefault("channel", "beta" if "-" in pkg["version"] or source["branch"] == "beta" else "stable")
    item = dict(pkg, source=sid, commit=pkg.get("commit", source["commit"]))
    pkg["trusted"] = bool(trust.approval(item, entries))
    # Catalog approval can list a port, but only this release can grant native access.
    pin = trust.approval(item) if pkg["kind"] == "Source" and pkg["trusted"] else None
    if pin and pin.get("native"):
      pkg.update(kind="Port", changes=["Native vehicle software", "Restart required", "Uses StarPilot Panda firmware"])
      if pin["native"]["dashcam"]:
        pkg["changes"].append("Dashcam Mode only")
    if policy.isolated(pkg):
      pkg["requiredProvider"] = "konik"
    if pkg.get("requiredProvider") and pkg["kind"] != "Source":
      pkg["changes"] = [*pkg["changes"], "Requires Konik instead of comma connect"]
  return dict(source, packages=list(packages.values()))


def check_inputs(item):
  if item["kind"] == "Source" or item.get("requires"):
    try:
      rule = native.approval(item) if item["kind"] == "Port" and "port" not in item else None
      reason, paths = compat.dependencies(item, compat.local_reader(compat.REPO), "HEAD", native=rule)
    except (OSError, subprocess.SubprocessError):
      raise Invalid("Couldn't check the installed StarPilot version.") from None
    require(not reason, f'{reason}. Review this module against your installed StarPilot version. {" ".join(paths[:1])}')


def installation(source, pkg, old, *, activate, rebuild=False):
  if old and not rebuild:
    same = old.get("manifest") == pkg["manifest"]
    require(old["version"] != pkg["version"] or (activate and same and not old["enabled"]) or (source["host"] == "local" and not same),
            "The publisher must change the version to update this package.")
    require((old["kind"] == "Source") == (pkg["kind"] == "Source"), "Module type changed. Review and uninstall the old copy first.")
  item = dict(pkg, api=1, pictures=[], source=source["id"], repo=source["name"], commit=pkg.get("commit", source["commit"]),
              enabled=activate or not old or old["enabled"], assets={})
  if item["kind"] == "Port":
    item.update(project=source["project"], host=source["host"])
  if values := module_values(item, old):
    item["settingValues"] = values
  return item


def fetch_assets(item, source, fetch, root, allowed):
  if item["kind"] in ("Port", "Source"):
    return
  source = dict(source, commit=item["commit"])
  for entry in item["files"]:
    path = entry["path"]
    if path.startswith("pictures/"):
      continue
    require(path in LIMITS)
    raw = fetch(item, raw_url(source, f'modules/{item["id"]}/files/{path}'), entry["size"])
    require(len(raw) == entry["size"] and digest(raw) == entry["sha256"], "Package integrity check failed")
    item["assets"][path] = validate_asset(path, raw, root, allowed)
  if item.get("starboard"):
    first = item["starboard"]["styles"][0]
    require(item["assets"]["theme.json"] == {k: v for k, v in first.items() if k != "name"}, "StarBoard fallback and first style differ")


def review(sources, installed, requests, vehicle, local):
  try:
    packages = plan.select(sources, installed, requests)
  except ValueError as exc:
    raise Invalid(str(exc)) from exc
  by_key = {(i["source"], i["id"]): i for i in installed}
  changes, rows = [], []
  for pkg in packages:
    key = pkg["source"], pkg["id"]
    src, old = lookup(sources, key[0]), by_key.get(key)
    require(local or not (pkg.get("port") or src["host"] == "local" or src.get("private")), "Use a direct local Galaxy connection.")
    require(not pkg["vehicles"] or vehicle in pkg["vehicles"], f'{pkg["name"]} needs a matching vehicle.')
    require(native.provider_ready(pkg), f'{pkg["name"]} · {native.PROVIDER_MESSAGE}')
    check_inputs(pkg)
    item = installation(src, pkg, old, activate=True)
    by_key[key] = item
    changes.append(item)
    change = "Install" if not old else "Enable" if old.get("manifest") == item["manifest"] else "Update"
    if old and not old["enabled"] and change == "Update":
      change = "Update and enable"
    rows.append({"source": key[0], "id": key[1], "manifest": item["manifest"], "commit": item["commit"],
                 "operation": change, "previous": old["version"] if old else ""})
  result = list(by_key.values())
  check_packages(result)
  owners, overlap = {}, set()
  for item in result:
    if not item["enabled"]:
      continue
    for entry in item.get("files", []):
      path = entry["path"]
      if path.startswith(("pictures/", "extension/", "radar/")) or path in ("hooks.py", "radar.py", "models.json"):
        continue
      if item.get("starboard") and path == "theme.json":
        continue
      if path in owners:
        require(path not in LIMITS, f'{item["name"]} and {owners[path]} both use {path}. Disable one first.')
        overlap.add(path)
      owners[path] = item["name"]
  return result, changes, {"packages": rows, "merge": sorted(overlap), "restart": any(i["kind"] == "Port" for i in changes)}



def isolation(installed):
  # Leave the vehicle stack and its dependencies intact during a parked diagnosis.
  active = [p for p in installed if p["enabled"]]
  pinned = {(p["source"], p["id"]) for p in active if p["kind"] in ("Port", "Source", "Vehicle", "Models") and
            not (p.get("port", {}).get("extension") and not p["port"].get("platforms") and not p["port"].get("system")
                 and not p["port"].get("hooks") and not p["port"]["extension"].get("bindings") and not policy.isolated(p))}
  while True:
    before = len(pinned)
    for item in active:
      if (item["source"], item["id"]) in pinned:
        pinned.update(key for key, _, _ in plan.requirements(item))
    if len(pinned) == before:
      break
  pool = [(p["source"], p["id"]) for p in active if (p["source"], p["id"]) not in pinned]
  disabled = set(pool[:(len(pool) + 1) // 2])
  disabled.update(compat.relationship_issues(active, disabled))
  return [list(key) for key in pool if key in disabled] if not disabled & pinned else []


def clean(root, state):
  saved = [p for _, items in history.entries(root) for p in items]
  retained = set(state["sources"]) | {v for i in state["installed"] + saved for v in i["assets"].values() if type(v) is str}
  private = root / "private"
  if private.is_dir() and not private.is_symlink():
    keep_private = {native.extensions.secret_file(root, i, r["id"]) for i in state["installed"]
                    for r in i.get("settings", []) if r["type"] == "secret"}
    for path in private.iterdir():
      if re.fullmatch("[0-9a-f]{64}", path.name) and path not in keep_private:
        path.unlink(missing_ok=True)
  snapshots = root / "snapshots"
  if snapshots.is_dir() and not snapshots.is_symlink():
    from openpilot.starpilot.software.zerog_snapshots import directory as snapshot_dir
    keep_snapshots = {snapshot_dir(root, i) for i in state["installed"] + saved + native.members(state.get("native", {}).get("good")) if plan.workers(i)}
    for path in snapshots.iterdir():
      if re.fullmatch("[0-9a-f]{64}", path.name) and path not in keep_snapshots and path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
  inputs = root / "inputs"
  if inputs.is_dir() and not inputs.is_symlink():
    packages = state["installed"] + saved + native.members(state.get("native", {}).get("good"))
    hashes = {f["sha256"] for i in packages if i.get("slot") for f in i.get("files", [])}
    hashes.update("base-" + sha for i in packages if i.get("slot") for sha in i.get("requires", {}).values())
    for path in inputs.iterdir():
      if re.fullmatch("[0-9a-f]{64}|base-[0-9a-f]{40}", path.name) and path.name not in hashes:
        path.unlink(missing_ok=True)
  keep = {i.get("slot") for i in state["installed"] if i["enabled"] or not i.get("combined")} | {(state.get("native", {}).get("good") or {}).get("slot")}
  keep.add(state.get("native", {}).get("trial"))
  keep.add(state.get("native", {}).get("prepared", {}).get("slot"))
  keep.add(os.environ.get("STARPILOT_ZEROG_SLOT"))
  for directory in (root / "ports", root / "model-cache"):
    if directory.is_dir() and not directory.is_symlink():
      for path in directory.iterdir():
        if re.fullmatch("[0-9a-f]{64}", path.name) and path.name not in keep and not path.is_symlink():
          shutil.rmtree(path)
  for file in root.iterdir():
    if re.fullmatch(r"[0-9a-f]{64}\.(json|wav|png)", file.name) and file.stem not in retained:
      file.unlink(missing_ok=True)


def module_request(payload, allowed):
  require(type(payload) is dict and set(payload) == {"id", "action", "data"} and type(payload["data"]) is dict and
          all(type(payload[k]) is str and re.fullmatch(SLUG, payload[k]) for k in ("id", "action")), "Invalid module request")
  require(LOCK.acquire(blocking=False), "ZeroG is busy. Try again shortly.")
  try:
    return native.module_request(payload, allowed)
  finally:
    LOCK.release()


def manage(payload, allowed, vehicle, root=ROOT, fetch=download, selection=None, *, local=False, tokens=None, revision_only=False):
  require(LOCK.acquire(blocking=False), "ZeroG is busy. Try again shortly.")
  cleanup = False
  try:
    message = ""
    if revision_only:
      require(payload is None and local and allowed() and not safe_mode(root), "Park and reload ZeroG directly.")
    if not local:
      tokens = None
    if payload is not None and "token" in payload:
      require(tokens is not None and payload.get("action") in ("inspect", "add"), "Connect directly to Galaxy to use a token.")
      require(type(payload["token"]) is str and bool(payload["token"]), "Enter an access token.")
    try:
      state = read_state(root)
    except (ValueError, RecursionError):
      require(not revision_only, "Repair ZeroG first.")
      path = root / "state.json"
      require(not root.is_symlink() and stat.S_ISREG(path.lstat().st_mode), "Check ZeroG storage before recovery.")

      def damaged_revision():
        info = path.lstat()
        return digest(encode([info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]))

      if payload is None:
        return {"sources": [], "installed": [], "damaged": True, "local": local, "parked": allowed(),
                "safeMode": safe_mode(root), "revision": damaged_revision(), "starpilotVersion": DISPLAY_VERSION}
      with compat.exclusive(Invalid):
        require(local and payload.get("action") == "repair" and safe_mode(root), "Use a direct connection in Safe Mode.")
        require(payload.get("revision") == damaged_revision() and allowed(), "Park and reload ZeroG before recovery.")
        # Keep the damaged file for diagnosis. Never run package cleanup on a failed read.
        backup = root / ("damaged-" + payload["revision"] + ".json")
        require(not os.path.lexists(backup), "A backup already exists. Check ZeroG storage.")
        os.rename(path, backup)
        sync_dir(root)
        state = read_state(root)
      if tokens is not None:
        tokens.clear()
      payload = None
      message = "Saved the damaged list on this device. Exit Safe Mode to add your packages again."
    approved, entries, serial, due = store.load(root)
    bundled, listing_hash, expired = featured.load(root, approved)
    due = due or expired
    if "hidden" not in state:
      legacy = trust.key("github", "firestar5683/ZeroG", "main")
      state["hidden"] = [legacy] if (root / "state.json").exists() and "default" not in state["sources"] else []
    def revision():
      if listing_hash:
        return digest(encode([state, serial, listing_hash]))
      return digest(encode([state, serial] if serial else state))

    if revision_only:
      return {"revision": revision()}

    if payload is not None and payload.get("action") in ("serviceAction", "clearHistory", "checkpoint", "forgetProfile", "secret"):
      require(local and allowed() and not safe_mode(root) and payload.get("revision") == revision(), "Park and reload ZeroG directly.")
      with compat.exclusive(Invalid):
        require(state["installed"] == read_state(root)["installed"], "Module list changed. Reload ZeroG.")
        if payload["action"] == "serviceAction":
          from openpilot.starpilot.galaxy import zerog_panels
          zerog_panels.action(payload, allowed, root)
          return {"message": "Action queued."}
        elif payload["action"] == "secret":
          item = lookup(state["installed"], payload["id"], payload["source"])
          row = lookup(module_rows(item), payload["key"])
          require(row["type"] == "secret" and valid_setting(row, payload["value"]), "Invalid private setting")
          path = native.extensions.secret_file(root, item, row["id"])
          path.parent.mkdir(mode=0o700, exist_ok=True)
          require(not root.is_symlink() and not path.parent.is_symlink() and allowed())
          if payload["value"]:
            save(path, payload["value"].encode(), allowed)
          else:
            path.unlink(missing_ok=True)
          sync_dir(path.parent)
          message = "Private field updated. Restart the service to apply."
        elif payload["action"] == "forgetProfile":
          path = next((path for path, _ in history.entries(root, named=True) if path.stem == payload["key"]), None)
          require(path and allowed(), "Check the selected setup.")
          path.unlink()
          sync_dir(path.parent)
          cleanup = True
          message = "Saved setup removed."
        elif payload["action"] == "clearHistory":
          for path, _ in history.entries(root, named=False):
            path.unlink(missing_ok=True)
          cleanup = True
          message = "Restore points cleared."
        else:
          require(not state.get("native", {}).get("trial"), "Wait for startup to finish.")
          root.mkdir(parents=True, mode=0o700, exist_ok=True)
          history.remember(root, encode(state["installed"]), allowed, name=payload.get("name", ""))
          cleanup = True
          message = "Restore point saved."
      payload = None
    failed = []
    if payload is not None and payload.get("action") == "refreshStore":
      require(not safe_mode(root), "Exit Safe Mode first.")
      require(payload.get("revision") == revision(), "Catalog changed. Reload ZeroG.")
      approved, entries, serial, snapshot = store.refresh(root, serial, allowed)
      bundled, listing_hash, failed = featured.refresh(root, listing_hash, allowed, fetch, approved, snapshot)
      due = False
      payload = None
      message = "Couldn’t check " + ", ".join(failed) + "." if failed else "ZeroG catalog updated."
    if payload is not None and payload.get("action") == "disconnect":
      require(allowed() and payload.get("revision") == revision(), "Park and reload ZeroG.")
      require(tokens is not None and payload["source"] in tokens, "Connect directly to Galaxy to forget a token.")
      del tokens[payload["source"]]
      payload = None
      message = "Token forgotten for this session."
    catalogs = {}
    sources = []
    installed = state["installed"]
    for sha in state["sources"]:
      if sha == "default" or sha.startswith("default-"):
        continue
      try:
        source = load_catalog(root, sha)
      except (FileNotFoundError, ValueError, RecursionError):
        message = "A saved source is missing or damaged. Add it again to restore its listings."
        continue
      catalogs[source["id"]] = sha
      sources.append(source)
    for sid, source in bundled.items():
      if sid not in state["hidden"] and sid not in catalogs:
        sources.append(source)
        catalogs[sid] = "default-" + sid
    for sid in {row["source"] for row in installed} - catalogs.keys():
      # A retired listing must never prevent disabling or uninstalling a local copy.
      sources.append({"id": sid, "name": "Retired source", "project": "", "host": "", "commit": "", "branch": "", "packages": []})
      catalogs[sid] = "default-" + sid
    sources = [listing(src, bundled, entries) for src in sources]
    recovery = safe_mode(root)
    old_native = encode(state.get("native"))
    old_port = native.selected(state)
    before = native.members(old_port)
    staged = None
    old_vehicle = state["active"].get("vehicle.json")
    if payload is not None:
      require(allowed(), "Park before managing ZeroG.")
      require(payload["revision"] == revision(), "Catalog changed. Reload ZeroG.")
      if payload["action"] in ("plan", "apply"):
        require(not recovery and not state.get("native", {}).get("trial"), "Wait for startup to finish.")
        selection_vehicle = vehicle()
        proposed, changes, report = review(sources, installed, payload["requests"], selection_vehicle, local)
        signature = digest(encode([revision(), selection_vehicle, report]))
        if payload["action"] == "plan":
          return dict(report, signature=signature)
        require(payload.get("signature") == signature and len(changes) == len(payload["approvals"]), "Review these changes again.")
        for change, approval in zip(changes, payload["approvals"], strict=True):
          confirm_owner(approval, lookup(sources, change["source"]), change["id"], change["commit"])
          confirm_release(approval, change, local)
          if "port" in change:
            change["consent"] = change["manifest"]
      root.mkdir(parents=True, mode=0o700, exist_ok=True)
      require(not root.is_symlink())
      previous = encode(installed)
      cleanup = True
      deadline = time.monotonic() + 35

      upload = None

      def development():
        nonlocal upload
        require(local and allowed(), "Use a direct, parked Galaxy connection to review development files.")
        if upload is None:
          from openpilot.starpilot.galaxy.zerog_development import Upload
          upload = Upload(root)
        return upload

      options = {"connection": policy.Connection()} if fetch is download else {}

      def get(url, limit, *, auth=None):
        if url.startswith("local://"):
          return development().get(url, limit)
        require(time.monotonic() < deadline and allowed(), "Request expired or no longer parked.")
        if auth:
          url, headers = private_request(*auth, url)
          return fetch(url, limit, allowed, deadline, headers=headers, **options)
        return fetch(url, limit, allowed, deadline, **options)

      def authenticated(source):
        if not source.get("private"):
          return None
        sid = source["id"]
        require(tokens is not None and sid in tokens, "Reconnect the private repo under Sources in local Galaxy.")
        require(sid == trust.key(source["host"], source["project"], source["branch"]), "Invalid private source")
        return source["host"], source["project"], tokens[sid]

      def package_get(package, url, limit):
        source = lookup(sources, package["source"])
        return get(url, limit, auth=authenticated(source))

      action = payload["action"]
      require(not recovery or action == "leaveSafeMode", "Exit Safe Mode first. Your modules will stay disabled.")
      if action == "leaveSafeMode":
        require(recovery, "Safe Mode is already off.")
        message = "Safe Mode is off. All modules are still disabled."
      elif action in ("inspect", "add", "refresh", "import"):
        auth = None
        if action == "import":
          updated = development().catalog()
        elif action != "refresh":
          if "token" in payload:
            spec = source_ref(payload["host"], payload["ref"])
            require(spec[0] == payload["host"], "Select the same provider as the repository URL.")
            auth = spec[0], spec[1], payload["token"]
          else:
            spec = public_ref(payload["host"], payload["ref"], get)
        else:
          old = lookup(sources, payload["source"])
          require(old["host"] != "local", "Review the new upload under Sources.")
          spec = old["host"], old["project"], old["branch"]
          auth = authenticated(old)

        def repo_get(url, limit):
          return get(url, limit, auth=auth)

        if action == "inspect":
          return {"source": resolve_source(*spec, repo_get)}
        if action == "refresh" and catalogs[old["id"]].startswith("default-"):
          require(old["id"] in bundled, "Source retired. Remove installed packages first.")
          updated = bundled[old["id"]]
        elif action != "import":
          updated = catalog(*spec, repo_get, approval=payload if action == "add" else None)
          if auth:
            updated["private"] = True
          if action == "add" and payload.get("shared"):
            shared = lookup(updated["packages"], payload["id"])
            require(payload["commit"] == updated["commit"] and payload["shared"] == shared["url"] + "#zerog=" + quote(updated["branch"], safe=""),
                    "This package link has changed. Ask for a new link.")
          if updated["id"] in state["hidden"]:
            state["hidden"].remove(updated["id"])
        sources = [s for s in sources if s["id"] != updated["id"]] + [listing(updated, bundled, entries)]
        require(len(sources) <= 12 + len(bundled), "Remove a source before adding another.")
        raw = encode(updated)
        require(len(raw) <= 512 * 1024, "Catalog too large")
        if updated is not bundled.get(updated["id"]):
          catalogs[updated["id"]] = digest(raw)
          save(root / (digest(raw) + ".json"), raw, allowed)
        message = f'{updated["name"]} · {len(updated["packages"])} packages'
      elif action == "apply":
        for change in changes:
          fetch_assets(change, lookup(sources, change["source"]), package_get, root, allowed)
        installed = state["installed"] = proposed
        message = "Installed the reviewed changes."
      elif action == "restore":
        require(local and payload.get("authorize") == payload["key"] and not state.get("native", {}).get("trial"),
                "Review the restore point and approve it directly from Galaxy.")
        installed = history.restore(root, payload["key"], {s["id"] for s in sources if s["project"]}, vehicle)
        state["installed"] = installed
        message = "Restored modules and settings."
      elif action == "disableBlocked":
        report = compat.blocked(root, state)
        require(report and report["target"] == payload.get("target"), "This update changed. Check for updates again.")
        for conflict in report["conflicts"]:
          lookup(installed, conflict["id"], conflict["source"])["enabled"] = False
        message = "Incompatible modules disabled. Retry your update in Software."
      elif action == "isolate":
        require(local and not state.get("native", {}).get("trial"), "Connect directly after startup.")
        candidates = isolation(installed)
        require(candidates and payload.get("disable") == candidates, "Setup changed. Review again.")
        for item in installed:
          if [item["source"], item["id"]] in candidates:
            item["enabled"] = False
        message = "Test the remaining modules while parked. Restore your saved setup to undo."
      elif action == "reset":
        for item in installed:
          item["enabled"] = False
        message = "All modules disabled."
      else:
        source = lookup(sources, payload["source"])
        sid = source["id"]
        if action == "configure":
          require(local and not recovery and not state.get("native", {}).get("trial"), "Use a parked direct connection after startup.")
          target = lookup(installed, payload["id"], sid) if payload.get("installed") else lookup(source["packages"], payload["id"])
          require(policy.isolated(target) and payload.get("provider") == "konik" and payload.get("manifest") == target["manifest"],
                  "Review the selected package and destination.")
          confirm_owner(payload, source, target["id"], target.get("commit"))
          confirm_release(payload, target, local)
          try:
            native.request_provider(target, payload.get("providerRevision"), allowed)
          except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Invalid("Could not change cloud settings. Check Data & Connections.") from exc
          message = "Konik selected. Reboot while parked, then return here to finish installation."
        elif action == "remove":
          require(not any(i["source"] == sid for i in installed), "Uninstall this source’s modules first.")
          sources.remove(source)
          if sid in bundled and sid not in state["hidden"]:
            state["hidden"].append(sid)
        elif action in ("install", "track", "rebuild"):
          require(local or source["host"] != "local", "Connect directly to Galaxy for development builds.")
          p = lookup(source["packages"], payload["id"])
          require((p["kind"] == "Source") == (action == "track"), "Source packages can only be tracked.")
          source = dict(source, commit=p.get("commit", source["commit"]))
          confirm_owner(payload, source, p["id"])
          confirm_release(payload, p, local)
          require(native.provider_ready(p), native.PROVIDER_MESSAGE)
          check_inputs(dict(p, source=sid))
          require(not p["vehicles"] or vehicle() in p["vehicles"], "This package needs a matching vehicle.")
          old_item = next((i for i in installed if (i["source"], i["id"]) == (sid, p["id"])), None)
          if action == "rebuild":
            require(p["kind"] == "Port" and old_item and old_item.get("manifest") == p["manifest"], "Rebuild needs the same approved port.")
          candidate = installation(source, p, old_item, activate=False, rebuild=action == "rebuild")
          if "port" in candidate:
            candidate["consent"] = candidate["manifest"]
          position = installed.index(old_item) if old_item else len(installed)
          installed[position:position + 1] = [candidate]
          check_packages(installed)
          fetch_assets(candidate, source, package_get, root, allowed)
          message = f'{p["name"]} installed.' if action == "install" else "Tracking source compatibility. No source installed."
          if p["kind"] == "Port":
            staged = installed[position]
            message = "Port checks passed."
            if p.get("port", {}).get("system"):
              message = "System build verified. Restart while parked to try it."
            elif p.get("port", {}).get("extension"):
              message = "Extension checked. Restart while parked to apply."
            elif p.get("port", {}).get("hooks"):
              message = "Runtime hooks checked. Restart while parked to apply."
            elif action == "rebuild" and not p.get("port", {}).get("firmware") and not p.get("port", {}).get("radar"):
              message = "Panda built and port checks passed. Release firmware retained."
        else:
          item = lookup(installed, payload["id"], sid)
          if action == "setting":
            require(item["kind"] != "Source", "Tracked source has no running settings.")
            row = lookup(module_rows(item), payload["key"])
            require(row["type"] != "secret" and valid_setting(row, payload["value"]), "Invalid value for this module setting.")
            item.setdefault("settingValues", {})[row["id"]] = payload["value"]
            for good in native.members(state.get("native", {}).get("good")):
              if (item.get("slot"), item["source"], item["id"], item["manifest"]) == (good["slot"], good["source"], good["id"], good["manifest"]):
                good["settingValues"] = dict(item["settingValues"])
            message = "Saved. Restart while parked to apply port settings." if item.get("slot") else "Saved."
          elif action == "uninstall":
            installed.remove(item)
          else:
            require(action in ("enable", "disable"))
            require(action != "enable" or not item["vehicles"] or vehicle() in item["vehicles"], "Vehicle mismatch.")
            if action == "enable":
              require(source["project"], "This source has been retired.")
              confirm_owner(payload, source, item["id"], item["commit"])
              confirm_release(payload, item, local)
              require(native.provider_ready(item), native.PROVIDER_MESSAGE)
              check_inputs(item)
            item["enabled"] = action == "enable"
      ports = [i for i in installed if i["kind"] == "Port" and i["enabled"]]
      changed = before != ports
      if staged or changed:
        check_packages(installed)
        build = [staged] if staged and not staged["enabled"] else ports
        if build:
          require(not state.get("native", {}).get("trial"), "Wait for startup checks to finish.")
          deadline = time.monotonic() + (900 if any(i.get("port", {}).get("system") for i in build) else 180)
          try:
            if (action == "enable" and len(build) == 1 and not build[0].get("combined") and
                (not compat.rebuildable(build[0]) or compat.local_reader(compat.REPO)("rev-parse", "HEAD").strip() == compat.built_for(build[0]))):
              native.check_slot(root, build[0])
            else:
              require(local or not any("port" in i for i in build), "Use a direct local Galaxy connection to rebuild these modules.")
              native.stage(root, build[0], get, allowed, rebuild=action == "rebuild", others=build[1:], package_get=package_get)
          except (ValueError, OSError, subprocess.SubprocessError) as e:
            raise Invalid(str(e) if isinstance(e, ValueError) else "Native build failed. Your previous install is unchanged.") from e
        removed = set((old_port or {}).get("platforms", [])) - {p for i in ports for p in i["platforms"]}
        if removed and selection:
          saved = selection()
          require(saved.readable and saved.valid and saved.platform not in removed,
                  "Switch to Auto in Vehicle Settings before disabling this port.")
      if native.summary(state)["pending"]:
        if (native.selected(state) or {}).get("port", {}).get("system"):
          message = "Restart while parked to apply the system package."
        elif (native.selected(state) or {}).get("port", {}).get("extension"):
          message = "Restart while parked to apply the module changes."
        else:
          message = "Restart while parked to apply the vehicle change."
        if (native.selected(state) or {}).get("port", {}).get("firmware"):
          message = "Build verified. Reboot with the vehicle off. Keep power connected while Panda updates."
      state["sources"] = [catalogs[s["id"]] for s in sources]
      state["active"] = resolve(installed)
      if staged or changed:
        state.get("native", {}).pop("prepared", None)
      raw = encode(state)
      pending = native.selected(state)
      if pending and native.summary(state)["pending"]:
        # Reserve room for both the startup trial and the confirmed rollback snapshot.
        for meta in (dict(state.get("native", {}), trial=pending["slot"]), {"good": pending}):
          require(len(encode(dict(state, native=meta))) + 1024 <= MAX_STATE, "ZeroG storage limit reached")
      require(len(raw) <= MAX_STATE, "ZeroG storage limit reached")
      with compat.exclusive(Invalid):
        require(encode(read_state(root).get("native")) == old_native, "Port state changed during startup. Reload ZeroG.")
        if action == "apply":
          require(read_state(root)["installed"] == json.loads(previous)
                  and vehicle() == selection_vehicle, "Setup changed. Review again.")
          require(all(native.provider_ready(i) for i in changes), native.PROVIDER_MESSAGE)
        if action == "disableBlocked":
          require(compat.blocked(root, read_state(root)) == report, "Update changed. Check again.")
        if old_vehicle and state["active"].get("vehicle.json") != old_vehicle and selection is not None:
          selected = selection()
          require(selected.readable and selected.valid and selected.platform != old_vehicle["platform"],
                  "Switch to Auto in Vehicle Settings before changing this port.")
        require(safe_mode(root) == recovery, "Safe Mode changed. Reload ZeroG.")
        if staged or changed:
          for package in build:
            require(native.provider_ready(package), native.PROVIDER_MESSAGE)
            if "port" in package:
              require(compat.local_reader(compat.REPO)("rev-parse", "HEAD").strip() == compat.built_for(package),
                      "StarPilot changed during installation. Reload ZeroG and rebuild.")
        if action in ("install", "rebuild", "enable"):
          candidate = item if action == "enable" else p
          require(native.provider_ready(candidate), native.PROVIDER_MESSAGE)
        point = None
        if (action in ("apply", "isolate", "restore", "install", "enable", "uninstall", "disable", "reset", "disableBlocked", "track", "setting") and
            previous != encode(installed) and not recovery and not state.get("native", {}).get("trial")):
          point = history.remember(root, previous, allowed, pending=True)
        try:
          save(root / "state.json", raw, allowed)
        except (OSError, Invalid):
          if point:
            point.unlink(missing_ok=True)
            sync_dir(point.parent)
          raise
        sync_dir(root)
        # Only retire old restore points after the new state is durable.
        if point:
          try:
            history.prune(root)
          except OSError:
            message = (message or "Saved.") + " Couldn't remove old restore points."
        if tokens is not None:
          if action == "add" and auth:
            tokens[updated["id"]] = auth[2]
          for key in tokens.keys() - {s["id"] for s in sources if s.get("private")}:
            del tokens[key]
        if action == "leaveSafeMode":
          (root / "safe-mode").unlink()
          sync_dir(root)
    pictures = {(s["id"], p["id"], p["version"]): p["pictures"] for s in sources for p in s["packages"]}
    current = [{k: v for k, v in i.items() if k != "assets"} for i in installed]
    for item, original in zip(current, installed, strict=True):
      item["settings"] = module_rows(original) if item["kind"] != "Source" else []
      item["settingValues"] = module_values(original, original)
      if local:
        item["configured"] = [r["id"] for r in item["settings"] if r["type"] == "secret"
                              and native.extensions.secret_file(root, item, r["id"]).is_file()]
      item["trusted"] = bool(trust.approval(item, entries))
      if item["enabled"] and not recovery and item.get("port", {}).get("radar") == 2:
        item["radarReport"] = native.zerog_radar.last_report(item)
      item["pictures"] = pictures.get((item["source"], item["id"], item["version"]), [])
    for source in sources:
      source["default"] = catalogs[source["id"]].startswith("default-")
      if source.get("private"):
        source["connected"] = tokens is not None and source["id"] in tokens
    versions = {(p["source"], p["id"]): p["version"] for p in installed if p["enabled"] and p["kind"] != "Source"}
    def annotate(pkg, source):
      if pkg.get("depends") or pkg.get("optionalDepends"):
        pins = {**pkg.get("depends", {}), **pkg.get("optionalDepends", {})}
        pkg["matched"] = [key for key, pin in pins.items() if (source, key) in versions and plan.matches(versions[source, key], pin)]
    for source in sources:
      for pkg in source["packages"]:
        annotate(pkg, source["id"])
    for pkg in current:
      annotate(pkg, pkg["source"])
    provider_revision = None
    if local and not recovery:
      affected = [i for i in [*current, *(p for s in sources for p in s["packages"])] if policy.isolated(i)]
      if affected:
        try:
          from openpilot.starpilot.connect import provider
          status = provider.status()
          if status["active"] != "konik" and not status["restartRequired"]:
            provider_revision = status["revision"]
        except (OSError, KeyError, ValueError, TypeError):
          pass
        for package in affected:
          package["requiredProvider"] = "konik"
          package["providerRevision"] = provider_revision
    return {"accent": state["active"].get("starboardAccent"), "safeMode": safe_mode(root), "native": native.summary(state),
            "revision": revision(), "storeDue": due, "featuredFailures": failed, "local": local,
            "history": history.summaries(root) if local and not recovery else [],
            "isolate": isolation(installed) if local and not recovery else [],
            "development": local and (root / "inbox.zip").is_file(),
            "sources": sources, "installed": current, "starpilotVersion": DISPLAY_VERSION,
            "blocked": compat.blocked(root, state), "vehicle": vehicle(), "parked": allowed(), "message": message}
  except (wave.Error, EOFError) as e:
    raise Invalid("Invalid audio file") from e
  finally:
    try:
      if cleanup:
        # The updater may be building a slot that isn't in state.json yet.
        with compat.exclusive(Invalid):
          clean(root, read_state(root))
    except (OSError, TypeError, ValueError, KeyError):
      pass
    finally:
      LOCK.release()
