from copy import deepcopy

import pytest

from openpilot.starpilot.models.catalog import CATALOG_PATH
from openpilot.starpilot.models.chronos_plan import CHRONOS_FORMAT, CHRONOS_SHA256, CHRONOS_SIZE
from openpilot.starpilot.models.manager import ModelError, read_json, validate_manifest


def test_manifest_admits_only_the_verified_chronos_package():
  document = read_json(CATALOG_PATH)
  chronos = next(row for row in document["models"] if row["id"] == "chronos")
  assert validate_manifest(document)["chronos"]["artifact_format"] == CHRONOS_FORMAT
  assert chronos["artifact_sha256"] == CHRONOS_SHA256 and chronos["artifact_size"] == CHRONOS_SIZE

  for field, value in (("id", "chronos-copy"), ("artifact_sha256", "0" * 64), ("artifact_size", CHRONOS_SIZE + 1),
                       ("model_lab_eligible", True), ("uses_external_gpu", True), ("artifact_chunk_count", 1)):
    altered = deepcopy(document)
    selected = next(row for row in altered["models"] if row["id"] == "chronos")
    selected[field] = value
    with pytest.raises(ModelError):
      validate_manifest(altered)
