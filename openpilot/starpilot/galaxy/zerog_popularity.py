"""Public package usage in parked Stats reports and read-only rankings in Browse."""
import hashlib
import os
import re
import stat

from openpilot.starpilot import zerog as runtime
from openpilot.starpilot.galaxy import zerog_featured as featured
from openpilot.starpilot.galaxy.zerog_store import load as load_store, resource

URL = "https://stats.firestar.link/zerog/popularity-v1.json"
CACHE = "popularity-v1.json"
MAX_SIZE = 128 * 1024


def key(source, module):
  # Use the repository and branch identity across package versions.
  return hashlib.sha256(f"{source}/{module}".encode()).hexdigest()[:24]


def public(source):
  return source.get("host") in ("github", "gitlab") and not source.get("private")


def active_keys():
  """Check local catalogs only. A private source can shadow a public listing."""
  root = runtime.ROOT
  try:
    state = runtime.read_state(root)
    slot = os.environ.get("STARPILOT_ZEROG_SLOT")
    enabled = {(p["source"], p["id"]) for p in state["installed"] if p["enabled"] and p["kind"] != "Source"
               and (not p.get("slot") or p["slot"] == slot)}
    if not enabled:
      return set()

    from openpilot.starpilot.galaxy import zerog as zg
    sources = {}
    if any(ref == "default" or ref.startswith("default-") for ref in state["sources"]):
      sources = featured.load(root, None)[0]
      if sources is None:
        sources = load_store(root)[0]
    for ref in state["sources"]:
      if re.fullmatch("[0-9a-f]{64}", ref):
        info = (root / (ref + ".json")).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 512 * 1024:
          return set()
        source = zg.load_catalog(root, ref)
        sources[source["id"]] = source
    return {key(sid, p["id"]) for sid, source in sources.items() if public(source)
            for p in source["packages"] if (sid, p["id"]) in enabled}
  except featured.ERRORS:
    return set()


def _parse(raw):
  from openpilot.starpilot.galaxy import zerog as zg
  zg.require(len(raw) <= MAX_SIZE)
  data = zg.decode(raw)
  packages = data["packages"]
  zg.require(type(data["updated"]) is int and data["updated"] > 0 and type(packages) is dict)
  for name, counts in packages.items():
    zg.require(re.fullmatch("[0-9a-f]{24}", name) and type(counts) is list and len(counts) == 2)
    devices, change = counts
    zg.require(type(devices) is int and type(change) is int and 0 < devices <= 10_000_000 and abs(change) <= devices)
  return data["updated"], packages


def load(root):
  path = root / CACHE
  try:
    info = path.lstat()
    if stat.S_ISREG(info.st_mode) and info.st_size <= MAX_SIZE:
      return _parse(path.read_bytes())
  except featured.ERRORS:
    pass
  return 0, {}


def refresh(root, allowed):
  """A failed ranking fetch must never block a catalog refresh or erase good counts."""
  from openpilot.starpilot.galaxy import zerog as zg
  try:
    if allowed():
      raw = resource(URL, MAX_SIZE, timeout=2)
      if _parse(raw)[0] > load(root)[0]:
        zg.save(root / CACHE, raw, allowed)
        runtime.sync_dir(root)
  except featured.ERRORS:
    pass
