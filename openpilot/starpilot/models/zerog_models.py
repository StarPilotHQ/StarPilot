"""Driving models that ZeroG packages list in their authors' own repositories."""
import json
import logging
from pathlib import Path

from openpilot.starpilot import zerog
from openpilot.starpilot.models.catalog import ARTIFACT_ABI, COMPILER_REVISION, GENERATION

SOURCE_KEY = "zerog_source"
# Per-source limit. The combined model catalog has its own size check.
MAX_LIST = 32 * 1024


def path(root: Path) -> Path:
  return root / "zerog-models.json"


def packages() -> dict[str, str]:
  """Package names by source. Each compiler revision has its own list, so a build for another runtime is never offered."""
  try:
    return {f"{item['repository']}/{COMPILER_REVISION}": item["package"] for item in zerog.active().get("models", ())}
  except (KeyError, TypeError):
    return {}


def sources() -> tuple[str, ...]:
  return tuple(packages())


def models(root: Path, enabled: tuple[str, ...]) -> dict[str, dict]:
  from openpilot.starpilot.models.manager import read_json, validate_manifest
  try:
    rows = validate_manifest(read_json(path(root)))
  except (OSError, ValueError, TypeError):
    return {}
  return {mid: row for mid, row in rows.items() if row.get(SOURCE_KEY) in enabled}


def refresh(root: Path, opener) -> None:
  """A package whose repository can't be read keeps its last list."""
  from openpilot.starpilot.models.manager import MAX_MANIFEST, catalog, save_if_changed, validate_manifest
  enabled = sources()
  if not enabled:
    return
  from openpilot.starpilot.software.zerog_policy import Connection
  connection = Connection()
  rows = models(root, enabled)
  for source in enabled:
    if not connection.allowed():
      return
    try:
      with opener(f"{source}/manifest.json", timeout=10) as response:
        raw = response.read(MAX_LIST + 1)
      if len(raw) > MAX_LIST:
        raise ValueError("Model list is too large")
      found = validate_manifest({**json.loads(raw), "manifest_version": None})
    except Exception:
      logging.warning("ZeroG model list refresh failed", exc_info=True)
      continue
    rows = {mid: row for mid, row in rows.items() if row[SOURCE_KEY] != source}
    for mid, row in found.items():
      rows.setdefault(mid, {**row, SOURCE_KEY: source})
  official = catalog(root, ())
  save_if_changed(path(root), {"generation": GENERATION, "compiler_revision": COMPILER_REVISION, "artifact_abi": ARTIFACT_ABI,
                               "models": [row for mid, row in rows.items() if mid not in official]}, MAX_MANIFEST)
