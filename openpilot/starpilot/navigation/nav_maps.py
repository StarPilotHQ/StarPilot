"""Road maps for navigation-aware driving models: one downloadable file per state, province or country."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import time
import zlib
from collections.abc import Callable
from contextlib import suppress
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.models.nav_models import nav_models_enabled

ORIGIN = "https://huggingface.co/buckets/StarPilot-Driving/StarPilot-Resources/resolve/nav-maps/v1"
ROOT = Path("/data/media/0/starpilot/nav-maps")
BROKEN = (OSError, EOFError, zlib.error, sqlite3.Error)
COPIED = Path("/data/media/0/starpilot/navhead/gta_z15.sqlite")  # copied over by hand before maps could be downloaded
INDEX_VERSION = 1
MAX_INDEX = 256 * 1024
MAX_REGIONS = 500
MAX_MAP_BYTES = 2 * 1024 ** 3
MIN_FREE_BYTES = 1024 ** 3
CHUNK = 1024 * 1024
INDEX_SECONDS, INDEX_RETRY_SECONDS = 6 * 3600.0, 60.0
REGION_ID = re.compile(r"[a-z]{2}(-[a-z0-9]{1,24})?\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
ACTIONS = {"download": {"id"}, "delete": {"id"}, "cancel": set()}
BUSY = ("downloading", "verifying")


class NavMapError(Exception):
  def __init__(self, message: str, status: int = 409):
    super().__init__(message)
    self.status = status


class _Cancelled(Exception):
  pass


def validate_index(value) -> dict[str, dict]:
  if (not isinstance(value, dict) or value.get("version") != INDEX_VERSION or
      not isinstance(value.get("regions"), list) or len(value["regions"]) > MAX_REGIONS):
    raise ValueError("Unsupported map list")
  regions = {}
  for row in value["regions"]:
    if (not isinstance(row, dict) or not isinstance(row.get("id"), str) or not REGION_ID.fullmatch(row["id"]) or row["id"] in regions or
        any(not isinstance(row.get(key), str) or not 0 < len(row[key]) <= 80 for key in ("name", "country")) or
        type(row.get("size")) is not int or not 0 < row["size"] <= MAX_MAP_BYTES or
        not isinstance(row.get("sha256"), str) or not SHA256.fullmatch(row["sha256"])):
      raise ValueError("Invalid map list entry")
    regions[row["id"]] = {key: row[key] for key in ("id", "name", "country", "size", "sha256")}
  return regions


def installed(root: Path = ROOT) -> dict[str, dict]:
  """Finished downloads, by region id. The file name carries the hash it was checked against."""
  found = {}
  for path in sorted(root.glob("*.sqlite")):
    region, _, digest = path.stem.partition(".")
    if REGION_ID.fullmatch(region) and SHA256.fullmatch(digest) and path.is_file() and not path.is_symlink():
      found[region] = {"path": path, "sha256": digest, "size": path.stat().st_size}
  return found


class SQLiteArchive:
  min_zoom = max_zoom = 15

  def __init__(self, path: Path):
    self.db = sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)

  def get(self, z, x, y):
    if z != self.min_zoom:
      return None
    row = self.db.execute('SELECT d FROM t WHERE z=? AND x=? AND y=?', (int(z), int(x), int(y))).fetchone()
    if row is None:
      return None
    return gzip.decompress(row[0]) if row[0] else b''  # a mapped tile without roads

  def prefetch(self, tiles):
    pass

  def close(self):
    self.db.close()


class NavMapArchive:
  """Every downloaded region as one map."""
  min_zoom = max_zoom = 15

  def __init__(self, paths):
    self.maps = []
    for path in paths:
      archive = None
      try:
        archive = SQLiteArchive(path)
        archive.get(self.max_zoom, 0, 0)
      except BROKEN:
        if archive is not None:
          archive.close()
        continue
      self.maps.append(archive)

  def get(self, z, x, y):
    for index, archive in enumerate(self.maps):
      try:
        tile = archive.get(z, x, y)
      except BROKEN:
        continue
      if tile is not None:
        if index:
          self.maps.insert(0, self.maps.pop(index))
        return tile
    return None

  def prefetch(self, tiles):
    pass

  def close(self):
    for archive in self.maps:
      archive.close()


def open_maps(root: Path = ROOT, copied: Path = COPIED) -> NavMapArchive | None:
  paths = [row["path"] for row in installed(root).values()]
  archive = NavMapArchive([*paths, copied] if copied.is_file() else paths)
  return archive if archive.maps else None


class NavMapsOwner:
  def __init__(self, parked: Callable[[], bool], supported: Callable[[], bool] = nav_models_enabled, root: Path = ROOT,
               opener=urlopen, clock: Callable[[], float] = time.monotonic):
    self.parked, self.supported = parked, supported
    self.root, self.opener, self.clock = Path(root), opener, clock
    self.lock = threading.Lock()
    self.cancelled = threading.Event()
    self.regions: dict[str, dict] = {}
    self.index_at = -math.inf
    self.index_error = ""
    self.index_thread: threading.Thread | None = None
    self.thread: threading.Thread | None = None
    self.job: dict | None = None
    with suppress(OSError, ValueError):
      self.regions = validate_index(json.loads((self.root / "index.json").read_bytes()))

  @staticmethod
  def _true(check) -> bool:
    try:
      return bool(check())
    except Exception:
      return False

  def snapshot(self) -> dict:
    supported = self._true(self.supported)
    if supported:
      self._refresh_index()
    saved = installed(self.root)
    with self.lock:
      rows = [{"id": mid, "name": row["name"], "country": row["country"], "size": row["size"], "installed": mid in saved,
               "update": mid in saved and saved[mid]["sha256"] != row["sha256"]} for mid, row in self.regions.items()]
      rows += [{"id": mid, "name": mid.upper(), "country": "Other", "size": row["size"], "installed": True, "update": False}
               for mid, row in saved.items() if mid not in self.regions]
      return {"supported": supported or bool(saved), "parked": self._true(self.parked), "regions": rows,
              "loading": self.index_thread is not None and self.index_thread.is_alive(), "error": self.index_error,
              "job": dict(self.job) if self.job else None}

  def action(self, payload) -> dict:
    if type(payload) is not dict or payload.get("action") not in ACTIONS or set(payload) != {"action"} | ACTIONS[payload["action"]]:
      raise ValueError("Invalid map request")
    command, region = payload["action"], payload.get("id")
    if command != "cancel" and (not isinstance(region, str) or not REGION_ID.fullmatch(region)):
      raise ValueError("Unknown map")
    with self.lock:
      running = self.thread is not None and self.thread.is_alive()
      if command == "cancel":
        self.cancelled.set()
      else:
        if running:
          raise NavMapError("Another map is downloading")
        if not self._true(self.parked):
          raise NavMapError("Park your car before changing maps")
        if command == "delete":
          for path in [*self.root.glob(f"{region}.*.sqlite"), *self.root.glob(f"{region}.*.part")]:
            path.unlink(missing_ok=True)
          self.job = None
        else:
          if region not in self.regions:
            raise ValueError("Unknown map")
          self.cancelled.clear()
          row = self.regions[region]
          self.job = {"id": region, "name": row["name"], "state": "downloading", "received": 0, "total": row["size"], "error": ""}
          self.thread = threading.Thread(target=self._run, args=(row, self.job), daemon=True)
          self.thread.start()
    return self.snapshot()

  def _refresh_index(self) -> None:
    with self.lock:
      age = self.clock() - self.index_at
      if age < (INDEX_RETRY_SECONDS if self.index_error else INDEX_SECONDS) or (self.index_thread is not None and self.index_thread.is_alive()):
        return
      self.index_at = self.clock()
      self.index_thread = threading.Thread(target=self._load_index, daemon=True)
      self.index_thread.start()

  def _load_index(self) -> None:
    error = ""
    try:
      with self.opener(f"{ORIGIN}/index.json", timeout=20) as response:
        raw = response.read(MAX_INDEX + 1)
      if len(raw) > MAX_INDEX:
        raise ValueError("Map list is too large")
      regions = validate_index(json.loads(raw))
      self.root.mkdir(parents=True, exist_ok=True)
      temporary = self.root / "index.json.tmp"
      temporary.write_bytes(raw)
      os.replace(temporary, self.root / "index.json")
      with self.lock:
        self.regions = regions
    except Exception as reason:
      cloudlog.exception("nav map list failed")
      offline = isinstance(reason, OSError) and not isinstance(reason, HTTPError)
      error = ("The comma could not reach the map server. Connect it to Wi-Fi with internet to download maps." if offline else
               "The map server sent a list this comma could not read. Try again later.")
      if self.regions:
        error += " The list below was saved earlier."
    with self.lock:
      self.index_error = error

  def _check(self) -> None:
    if self.cancelled.is_set():
      raise _Cancelled("Download canceled")
    if not self._true(self.parked):
      raise _Cancelled("Paused when the car started. Download again to continue where it stopped.")

  def _run(self, row: dict, job: dict) -> None:
    partial = self.root / f"{row['id']}.{row['sha256']}.part"
    try:
      self.root.mkdir(parents=True, exist_ok=True)
      for old in self.root.glob("*.part"):
        if old != partial:
          old.unlink(missing_ok=True)
      self._fetch(row, partial, job)
      job["state"] = "verifying"
      with partial.open("rb") as stream:
        digest = hashlib.sha256()
        while data := stream.read(CHUNK):
          self._check()
          digest.update(data)
      if digest.hexdigest() != row["sha256"]:
        partial.unlink(missing_ok=True)
        raise ValueError("The map did not pass its check and was removed. Try again.")
      with self.lock:
        self._check()
        target = self.root / f"{row['id']}.{row['sha256']}.sqlite"
        os.replace(partial, target)
        for old in self.root.glob(f"{row['id']}.*.sqlite"):
          if old != target:
            old.unlink(missing_ok=True)
        job["state"] = "complete"
    except _Cancelled as reason:
      job.update(state="cancelled", error=str(reason))
    except ValueError as error:
      job.update(state="failed", error=str(error))
    except Exception:
      job.update(state="failed", error="The download stopped. Try again to continue where it stopped.")

  def _fetch(self, row: dict, partial: Path, job: dict) -> None:
    have = partial.stat().st_size if partial.is_file() else 0
    if have > row["size"]:
      partial.unlink()
      have = 0
    if shutil.disk_usage(self.root).free < row["size"] - have + MIN_FREE_BYTES:
      raise ValueError("Not enough storage on the comma for this map.")
    if have == row["size"]:
      job["received"] = have
      return
    request = Request(f"{ORIGIN}/{row['id']}.{row['sha256']}.sqlite", headers={"Range": f"bytes={have}-"} if have else {})
    with self.opener(request, timeout=30) as response:
      if have and response.status != 206:
        have = 0
      with partial.open("ab" if have else "wb") as out:
        job["received"] = have
        while data := response.read(CHUNK):
          self._check()
          have += len(data)
          if have > row["size"]:
            raise ValueError("The map is larger than expected. Try again later.")
          out.write(data)
          job["received"] = have
        out.flush()
        os.fsync(out.fileno())
    if have != row["size"]:
      raise OSError("Map download ended early")

  def close(self) -> None:
    self.cancelled.set()
    for thread in (self.thread, self.index_thread):
      if thread is not None:
        thread.join(timeout=2)
