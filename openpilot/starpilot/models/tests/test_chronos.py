from copy import deepcopy
import io
import json

import pytest

from openpilot.starpilot.models.catalog import CATALOG_PATH, MANIFEST_VERSION
from openpilot.starpilot.models.chronos_plan import CHRONOS_FORMAT, CHRONOS_SHA256, CHRONOS_SIZE
from openpilot.starpilot.models.manager import ModelError, ModelManager, catalog, read_json, validate_manifest


def chronos_manifest():
  document = read_json(CATALOG_PATH)
  document["manifest_version"] = MANIFEST_VERSION
  document["models"].append({
    "id": "chronos", "name": "Chronos", "version": "v16", "model_lab_eligible": False,
    "artifact_format": CHRONOS_FORMAT, "artifact_sha256": CHRONOS_SHA256,
    "artifact_size": CHRONOS_SIZE, "artifact_chunk_count": 3,
  })
  return document


def test_chronos_comes_from_versioned_online_catalog(tmp_path):
  def request(url, timeout):
    assert url.endswith(f"/manifests/model_names_v{MANIFEST_VERSION}.json")
    return io.BytesIO(json.dumps(chronos_manifest()).encode())

  assert "chronos" not in catalog(tmp_path)
  manager = ModelManager(root=tmp_path, parked=lambda: True, gpu_present=lambda: False, opener=request)
  try:
    manager._refresh()
    assert catalog(tmp_path)["chronos"]["artifact_format"] == CHRONOS_FORMAT
    with pytest.raises(ModelError):
      validate_manifest(read_json(CATALOG_PATH), online=True)
  finally:
    manager.close()


def test_manifest_admits_only_the_verified_chronos_package():
  document = chronos_manifest()
  chronos = next(row for row in document["models"] if row["id"] == "chronos")
  assert validate_manifest(document)["chronos"]["artifact_format"] == CHRONOS_FORMAT
  assert chronos["artifact_sha256"] == CHRONOS_SHA256 and chronos["artifact_size"] == CHRONOS_SIZE

  legacy = {key: value for key, value in document.items() if key != "manifest_version"}
  with pytest.raises(ModelError):
    validate_manifest(legacy)

  for field, value in (("id", "chronos-copy"), ("artifact_sha256", "0" * 64), ("artifact_size", CHRONOS_SIZE + 1),
                       ("model_lab_eligible", True), ("uses_external_gpu", True), ("artifact_chunk_count", 1)):
    altered = deepcopy(document)
    selected = next(row for row in altered["models"] if row["id"] == "chronos")
    selected[field] = value
    with pytest.raises(ModelError):
      validate_manifest(altered)
