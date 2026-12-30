"""Public sources shown in Browse. Listing a package grants no installation privileges."""
from http.client import HTTPException
from pathlib import Path
import re
import stat
import time

from openpilot.starpilot.galaxy import zerog_store as store

URL = f"https://huggingface.co/buckets/{store.BUCKET}/resolve/manifests/zerog_whitelist.json"
CACHE = "featured-v1.json"
REPOS = "Whitelisted Repos"
PACKAGES = "Whitelisted Packages"
ERRORS = (HTTPException, ImportError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError)


def selections(raw):
  """A repo selects all modules. owner/id selects one module from owner/ZeroG."""
  from openpilot.starpilot.galaxy import zerog as zg
  data = zg.decode(raw)
  zg.require(set(data) == {REPOS, PACKAGES} and all(type(rows) is list for rows in data.values()), "Invalid ZeroG whitelist")
  zg.require(len(data[REPOS]) + len(data[PACKAGES]) <= 512, "Too many ZeroG entries")
  result = {}
  for group in (REPOS, PACKAGES):
    for value in data[group]:
      ref = zg.label(value, 320).strip()
      host = "gitlab" if ref.startswith("gitlab:") else "github"
      ref = ref.removeprefix("gitlab:")
      if group == PACKAGES:
        if "#" in ref:
          ref, package = ref.rsplit("#", 1)
        else:
          ref, sep, package = ref.rpartition("/")
          zg.require(sep, "Use owner/package or owner/repo#package")
        zg.require(re.fullmatch(zg.SLUG, package), "Invalid featured package ID")
      spec = zg.source_ref(host, ref)
      if group == REPOS:
        result[spec] = None
      elif result.setdefault(spec, set()) is not None:
        result[spec].add(package)
  zg.require(len(result) <= 128, "Too many featured sources")
  return result


def selected_index(index, wanted):
  if wanted is None:
    return index
  # Apply the selection before requesting previews or validating unrelated packages.
  groups = []
  for group in (index, *index.get("editions", [])):
    modules = [m for m in group["modules"] if m["id"] in wanted]
    if modules:
      groups.append({"format": group["format"], "modules": modules})
  if groups:
    result = {"name": index["name"], **groups[0], "editions": groups[1:]}
    for field in ("categories", "discord", "issues"):
      if isinstance(index.get(field), dict):
        result[field] = {key: value for key, value in index[field].items() if key in wanted}
    return result
  return None


def unpack(raw):
  from openpilot.starpilot.galaxy import zerog as zg
  zg.require(len(raw) <= store.MAX_SIZE, "Featured packages exceed the catalog limit")
  rows = zg.decode(raw)["sources"]
  zg.require(type(rows) is list and len(rows) <= 128)
  sources = {}
  for row in rows:
    source = store.parse_source(row)
    zg.require(source["id"] not in sources, "Duplicate featured repository")
    sources[source["id"]] = source
  return sources, zg.digest(raw)


def load(root: Path, fallback):
  path = root / CACHE
  try:
    info = path.lstat()
    if stat.S_ISREG(info.st_mode) and info.st_size <= store.MAX_SIZE:
      return (*unpack(path.read_bytes()), not 0 <= time.time() - info.st_mtime < store.REFRESH_SECONDS)  # noqa: TID251
  except ERRORS:
    pass
  return fallback, "", True


def refresh(root: Path, previous, allowed, fetch, approved, snapshot):
  from openpilot.starpilot.galaxy import zerog as zg
  from openpilot.starpilot.software.zerog_policy import Connection
  zg.require(allowed() and not root.is_symlink(), "Park and sign in before checking the catalog.")
  deadline = time.monotonic() + 27
  remaining = 8 * 1024 * 1024
  options = {"connection": Connection(allow_cellular=True)} if fetch is zg.download else {}

  def get(url, limit):
    nonlocal remaining
    zg.require(allowed() and time.monotonic() < deadline and remaining > 0, "Featured source check stopped")
    data = fetch(url, min(limit, remaining), allowed, deadline, **options)
    remaining -= len(data)
    return data

  try:
    try:
      raw = store.resource(URL, 64 * 1024)
    except (OSError, HTTPException):
      if not previous:
        return approved, "", ["the featured list"]
      raise
    specs = selections(raw)
    saved = {}
    if previous:
      path = root / CACHE
      if not path.is_symlink() and path.stat().st_size <= store.MAX_SIZE:
        raw = path.read_bytes()
        if zg.digest(raw) == previous:
          saved = {tuple(row["spec"]): row for row in zg.decode(raw)["sources"]}
    rows, failed = [], []
    for spec, wanted in specs.items():
      old = saved.get(spec)
      ids = sorted(wanted) if wanted is not None else None
      try:
        source = zg.resolve_source(*spec, get)
        zg.check_issues(source, get)
        if old and old["commit"] == source["commit"] and old["selection"] == ids and old["branch"] == source["branch"]:
          # Tracker settings can change without a new commit.
          rows.append({**old, **source})
          continue
        index = selected_index(zg.decode(get(zg.raw_url(source, "zerog.json"), 256 * 1024)), wanted)
        if not index:
          continue
        catalog = zg.read_catalog(source.copy(), index, get)
        pictures = {p["id"]: p["pictures"] for p in catalog["packages"] if p["pictures"]}
        rows.append(dict(source, spec=spec, selection=ids, index=index, pictures=pictures))
      except zg.DownloadBlocked:
        raise
      except ERRORS:
        failed.append(spec[1])
        if not previous:
          # On first refresh only, the verified starter catalog can supply an offline copy.
          old = next((s for s in zg.decode(snapshot)["sources"] if (s["host"], s["project"]) == spec[:2]
                      and (not spec[2] or s["branch"] == spec[2])), None)
        if old and old.get("selection", False) == ids:
          rows.append(old)
        elif old and (index := selected_index(old["index"], wanted)):
          pictures = {k: v for k, v in old["pictures"].items() if wanted is None or k in wanted}
          rows.append(dict(old, spec=spec, index=index, pictures=pictures, selection=False))
    raw = zg.encode({"sources": rows})
    sources, digest = unpack(raw)
    zg.save(root / CACHE, raw, allowed)
    zg.sync_dir(root)
    return sources, digest, failed
  except zg.DownloadBlocked:
    raise
  except ERRORS:
    raise zg.Invalid("Couldn’t refresh featured packages. Showing saved listings.") from None
