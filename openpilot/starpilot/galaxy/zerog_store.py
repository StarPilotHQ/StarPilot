"""Signed package approvals and the offline starter catalog."""
import base64
from http.client import HTTPException
from pathlib import Path
import re
import stat
import time
from urllib.request import Request, urlopen

from openpilot.starpilot.galaxy import zerog_trust as trust

BUCKET = "StarPilot-Driving/StarPilot-Resources"
OBJECT = "manifests/zerog_v1.json"
URL = f"https://huggingface.co/buckets/{BUCKET}/resolve/{OBJECT}"
PUBLIC_KEY = bytes.fromhex("dd59f1948ec8e643bc66ac196f9a3a370512ffb501a6808ff8de91155ddf6cd9")
MAX_SIZE = 3 * 1024 * 1024
REFRESH_SECONDS = 3600
CACHE = "store-v1.json"


def download():
  return resource(URL, MAX_SIZE)


def resource(url, limit, *, timeout=6):
  from openpilot.starpilot.galaxy import zerog as zg
  from openpilot.starpilot.software.zerog_policy import Connection
  connection = Connection()
  zg.download_step(connection)
  with urlopen(Request(url, headers={"User-Agent": "StarPilot-ZeroG/1"}), timeout=timeout) as response:
    if not response.geturl().startswith("https://"):
      raise ValueError("Insecure catalog redirect")
    data = bytearray()
    while True:
      chunk = zg.download_step(connection, response, min(65536, limit + 1 - len(data)))
      if not chunk:
        return bytes(data)
      data.extend(chunk)
      if len(data) > limit:
        raise ValueError("Catalog too large")


def verify(raw):
  """Re-parse every module with this release's normal package rules, without network access."""
  from cryptography.exceptions import InvalidSignature
  from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
  from openpilot.starpilot.galaxy import zerog as zg

  zg.require(len(raw) <= MAX_SIZE, "ZeroG catalog too large")
  data = zg.decode(raw)
  signature = bytes.fromhex(data.pop("signature"))
  try:
    Ed25519PublicKey.from_public_bytes(PUBLIC_KEY).verify(signature, zg.encode(data))
  except InvalidSignature:
    raise zg.Invalid("Invalid catalog signature") from None
  revision = data["revision"]
  zg.require(data["schema"] == 1 and type(revision) is int and revision > 0)
  zg.require(type(data["sources"]) is list and len(data["sources"]) <= 128)
  sources, entries = {}, []
  for row in data["sources"]:
    source = parse_source(row)
    zg.require(source["id"] not in sources)
    sources[source["id"]] = source
    pins = {p["id"]: {"version": p["version"], "sha256": p["manifest"]} for p in source["packages"]}
    entries.append({k: source[k] for k in ("host", "project", "branch", "commit")} | {"packages": pins})
  return sources, entries, revision


def parse_source(row):
  """Reconstruct URLs and validate module metadata. Only verify() issues approvals."""
  from openpilot.starpilot.galaxy import zerog as zg
  host, project, branch = zg.source_ref(row["host"], row["project"] + "@" + row["branch"])
  zg.require(branch and re.fullmatch(zg.REV, row["commit"]))
  source = {"host": host, "project": project, "branch": branch, "commit": row["commit"], "id": trust.key(host, project, branch)}
  if type(row.get("issuesEnabled")) is bool:
    source["issuesEnabled"] = row["issuesEnabled"]
  source = zg.parse_catalog(source, trust.starter_index(source, row["index"]))
  for pkg in source["packages"]:
    images = row["pictures"].get(pkg["id"], [])
    zg.require(type(images) is list and len(images) == len(pkg["pictures"]))
    for image in images:
      zg.require(image.startswith("data:image/webp;base64,"))
      base64.b64decode(image.split(",", 1)[1], validate=True)
    pkg["pictures"] = images
  return source


def load(root: Path):
  from openpilot.starpilot.galaxy import zerog as zg
  cache = root / CACHE
  try:
    info = cache.lstat()
    if stat.S_ISREG(info.st_mode) and info.st_size <= MAX_SIZE:
      raw = cache.read_bytes()
      catalog = verify(raw)
      return (*catalog, not 0 <= time.time() - info.st_mtime < REFRESH_SECONDS)  # noqa: TID251 - compare filesystem wall time
  except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
    pass
  return zg.decode(trust.DEFAULT.read_bytes()), trust.pins(), 0, True


def refresh(root: Path, revision, allowed):
  from openpilot.starpilot.galaxy import zerog as zg
  zg.require(allowed() and not root.is_symlink(), "Park and sign in before checking the catalog.")
  try:
    raw = download()
    catalog = verify(raw)
    if catalog[2] < revision:
      raise ValueError("Outdated ZeroG catalog")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if catalog[2] == revision and (root / CACHE).read_bytes() != raw:
      raise ValueError("Conflicting catalog revision")
    zg.save(root / CACHE, raw, allowed)
    zg.sync_dir(root)
    return (*catalog, raw)
  except zg.DownloadBlocked:
    raise
  except (ImportError, HTTPException, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
    raise zg.Invalid("Couldn’t update the ZeroG catalog. Showing saved packages.") from None
