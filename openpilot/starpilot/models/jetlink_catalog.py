"""The big models Jetlink can run: the Jetlink model index the comma already keeps."""
from __future__ import annotations

import json
import re
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{64}")
REF = re.compile(r"[0-9a-f]{40}")
TRAILING_DATE = re.compile(r"\s*\([A-Z][a-z]+ \d{1,2}, \d{4}\)$")
MODEL_WORD = re.compile(r"\s*\bmodel\b", re.IGNORECASE)
MAX_INDEX = 4 << 20
PREFIX = "jetlink:"


def _dict(value) -> dict:
  return value if isinstance(value, dict) else {}


def _short(name: str) -> str:
  name = TRAILING_DATE.sub("", name) or name
  return " ".join(MODEL_WORD.sub("", name).split()) or name


def name_key(name: str) -> str:
  """A name to match a Jetlink model to the catalog's by: no case, emoji, "model" or "v" before a number."""
  words = re.sub(r"[^a-z0-9. ]", " ", name.lower())
  return " ".join(re.sub(r"\bv(?=\d)", "", MODEL_WORD.sub(" ", words)).split())


def catalog_versions(entries: dict) -> tuple[dict, dict]:
  """The catalog's big-model versions, by the ONNX each was built from and by name; a name two versions share has none."""
  by_sha, by_name = {}, {}
  for row in entries.values():
    version = row.get("version")
    if not row.get("uses_external_gpu") or not isinstance(version, str) or not version:
      continue
    sources = row.get("source_sha256")
    for sha in (sources.values() if isinstance(sources, dict) else [sources]):
      if isinstance(sha, str) and SHA.fullmatch(sha):
        by_sha[sha] = version
    key = name_key(str(row.get("name", "")))
    if key:
      by_name[key] = version if by_name.get(key, version) == version else None
  return by_sha, by_name


class JetlinkCatalog:
  def __init__(self, root: Path):
    self.root = root
    self._cache: tuple[tuple[int, int], dict] | None = None

  def index(self) -> dict | None:
    path = self.root / "jetlink" / "index.json"
    try:
      if path.is_symlink():
        return None
      st = path.stat()
      key = st.st_mtime_ns, st.st_size
      if self._cache is not None and self._cache[0] == key:
        return self._cache[1]
      if st.st_size > MAX_INDEX:
        return None
      data = json.loads(path.read_bytes())
    except (OSError, ValueError):
      return None
    if not isinstance(data, dict):
      return None
    self._cache = key, data
    return data

  def on_comma(self, sha256: str, size: int | None) -> bool:
    try:
      return size is not None and (self.root / "jetlink" / f"{sha256[:16]}.onnx").stat().st_size == size
    except OSError:
      return False

  def models(self) -> list[dict]:
    """The index's models, one per ONNX, leaving out any it listed from a guessed (ambiguous) match."""
    index = self.index()
    if index is None or not isinstance(index.get("models"), list):
      return []
    refs, onnx = _dict(index.get("refs")), _dict(index.get("onnx"))
    seen, out = set(), []
    for model in map(_dict, index["models"]):
      oid, ref, name = model.get("oid"), model.get("ref"), model.get("name")
      if not (isinstance(oid, str) and SHA.fullmatch(oid) and isinstance(name, str) and name) or oid in seen:
        continue
      if isinstance(ref, str) and _dict(refs.get(ref)).get("ambiguous"):
        continue
      seen.add(oid)
      size = _dict(onnx.get(oid)).get("size") or model.get("size")
      built = model.get("build_time")
      out.append({"id": PREFIX + oid[:16], "name": _short(name), "sha256": oid,
                  "size": size if type(size) is int and size > 0 else None,
                  "ref": ref if isinstance(ref, str) and REF.fullmatch(ref) else None,
                  "released": built[:10] if isinstance(built, str) else ""})
    return out
