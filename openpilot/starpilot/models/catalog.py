"""Reviewed local driving-model catalog. This module never loads model artifacts."""

from dataclasses import dataclass, replace
from functools import lru_cache
import json
from pathlib import Path


BUNDLED_CURRENT = "bundled-current"
DEFAULT_SMALL = "ch3"
DEFAULT_SMALL_SHA256 = "84905ee2bbbbb0429b8a1dec1becdd49e0c766dc0139642e291da1ff17e9b019"
DEFAULT_SMALL_SIZE = 85979859
RETIRED_CRUMBLY_SHA256 = {
  "77a61c43cbd093f93626817a0b8c290116a01d562396bd2d18988308740e7c08",
  "c1d8adad5f364cd0dc347946acf912f1f71ed45633fa9fba67a21a3201fd6805",
}
GENERATION = "v26"
MANIFEST_VERSION = 29
COMPILER_REVISION = "9d0446a4ba8a532c8b674fb6ad795af015cd9dcf"
ARTIFACT_ABI = "tinygrad_single_v1_arena"
NATIVE_ABI = "tinygrad_native_de04bef6"  # compiled for the runtime the bundled models use
SMALL_NAV = "small-nav"
SMALL_NAV_SHA256 = "dcada628a6b2e2bca22082fceb084aa61658400ee3c2711be2f740af9a133bb6"
CATALOG_PATH = Path(__file__).with_name("catalog-v26.json")


@dataclass(frozen=True)
class ModelEntry:
  model_id: str
  name: str
  source_sha256: str
  source_path: str
  compiler_revision: str
  artifact_abi: str
  selectable: bool
  version: str = "current"
  uses_external_gpu: bool = False


BUNDLED = (
  ModelEntry(
    model_id=BUNDLED_CURRENT,
    name="Scarab",
    source_sha256=DEFAULT_SMALL_SHA256,
    source_path="openpilot/selfdrive/modeld/models/ch3_driving_tinygrad.pkl",
    compiler_revision="9d0446a4ba8a532c8b674fb6ad795af015cd9dcf",
    artifact_abi=ARTIFACT_ABI,
    selectable=True,
    version="v16",
  ),
)

CATALOG = BUNDLED + tuple(ModelEntry(
  model_id=m["id"], name=m["name"],
  source_sha256=DEFAULT_SMALL_SHA256 if m["id"] == DEFAULT_SMALL else "",
  source_path="openpilot/selfdrive/modeld/models/ch3_driving_tinygrad.pkl" if m["id"] == DEFAULT_SMALL else "",
  compiler_revision=COMPILER_REVISION, artifact_abi=m.get("artifact_format", ARTIFACT_ABI), selectable=True,
  version=m["version"], uses_external_gpu=bool(m.get("uses_external_gpu", False)),
) for m in json.loads(CATALOG_PATH.read_text())["models"])

BY_ID = {entry.model_id: entry for entry in CATALOG}


def _document_identity(path: Path) -> tuple:
  try:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
  except OSError:
    return ()


def catalog_identities(root: Path) -> tuple:
  from openpilot.starpilot.models import zerog_models
  return (*map(_document_identity, (CATALOG_PATH, root / "catalog.json", zerog_models.path(root))), zerog_models.sources())


@lru_cache(maxsize=8)
def _cached_entries(root: Path, identities: tuple) -> dict[str, ModelEntry]:
  from openpilot.starpilot.models.manager import catalog
  entries = dict(BY_ID)
  for model_id, row in catalog(root, identities[-1]).items():
    entries[model_id] = (replace(BY_ID[model_id], name=row["name"]) if model_id in BY_ID else
                         ModelEntry(model_id, row["name"], "", "", COMPILER_REVISION, ARTIFACT_ABI,
                                    True, row["version"], row.get("uses_external_gpu", False)))
  return entries


def model_entries(root: Path | None = None) -> dict[str, ModelEntry]:
  """Resolve validated cached metadata without mutating the bundled catalog."""
  from openpilot.starpilot.models.manager import ROOT
  root = ROOT if root is None else root
  return _cached_entries(root, catalog_identities(root)).copy()


def resolve_selection(requested_id: str | None, *, root: Path | None = None) -> ModelEntry:
  """Resolve a saved request; absence means the bundled model, never an unknown ID."""
  model_id = DEFAULT_SMALL if requested_id in (None, BUNDLED_CURRENT) else requested_id
  entries = model_entries(root)
  if not isinstance(model_id, str) or model_id not in entries or not entries[model_id].selectable:
    raise ValueError("unqualified driving-model selection")
  return entries[model_id]
