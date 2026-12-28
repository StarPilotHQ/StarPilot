from copy import deepcopy
import io
import json

import pytest

from openpilot.starpilot.models.catalog import CATALOG_PATH, MANIFEST_VERSION
from openpilot.starpilot.models.chronos_plan import CHRONOS_FORMAT, CHRONOS_RELEASES, WARP_PART_SIZES
from openpilot.starpilot.models.manager import ModelError, ModelManager, catalog, read_json, validate_manifest


def chronos_manifest(*model_ids):
  document = read_json(CATALOG_PATH)
  document["manifest_version"] = MANIFEST_VERSION
  for model_id in model_ids or ("chronos",):
    release = CHRONOS_RELEASES[model_id]
    document["models"].append({
      "id": model_id, "name": "Chronos", "version": "v16", "model_lab_eligible": False,
      "artifact_format": CHRONOS_FORMAT, "artifact_sha256": release.sha256,
      "artifact_size": release.size, "artifact_chunk_count": release.chunk_count,
    })
  return document


def test_release_parts_add_up_to_the_package():
  for release in CHRONOS_RELEASES.values():
    assert len(release.part_sizes) == 1 + len(WARP_PART_SIZES) and release.part_sizes[1:] == WARP_PART_SIZES
    assert all(size > 0 for size in release.part_sizes) and sum(release.part_sizes) == release.size


def test_chronos_comes_from_versioned_online_catalog(tmp_path):
  def request(url, timeout):
    assert url.endswith(f"/manifests/model_names_v{MANIFEST_VERSION}.json")
    return io.BytesIO(json.dumps(chronos_manifest(*CHRONOS_RELEASES)).encode())

  assert not set(CHRONOS_RELEASES) & set(catalog(tmp_path))
  manager = ModelManager(root=tmp_path, parked=lambda: True, gpu_present=lambda: False, opener=request)
  try:
    manager._refresh()
    assert all(catalog(tmp_path)[model_id]["artifact_format"] == CHRONOS_FORMAT for model_id in CHRONOS_RELEASES)
    with pytest.raises(ModelError):
      validate_manifest(read_json(CATALOG_PATH), online=True)
  finally:
    manager.close()


@pytest.mark.parametrize("model_id", sorted(CHRONOS_RELEASES))
def test_manifest_admits_only_the_verified_chronos_package(model_id):
  release = CHRONOS_RELEASES[model_id]
  document = chronos_manifest(model_id)
  validated = validate_manifest(document)[model_id]
  assert validated["artifact_format"] == CHRONOS_FORMAT
  assert validated["artifact_sha256"] == release.sha256 and validated["artifact_size"] == release.size

  legacy = {key: value for key, value in document.items() if key != "manifest_version"}
  with pytest.raises(ModelError):
    validate_manifest(legacy)

  for field, value in (("id", "chronos-copy"), ("artifact_sha256", "0" * 64), ("artifact_size", release.size + 1),
                       ("model_lab_eligible", True), ("uses_external_gpu", True), ("artifact_chunk_count", 1)):
    altered = deepcopy(document)
    selected = next(row for row in altered["models"] if row["id"] == model_id)
    selected[field] = value
    with pytest.raises(ModelError):
      validate_manifest(altered)


@pytest.mark.parametrize("model_id,foreign_id", [(a, b) for a in sorted(CHRONOS_RELEASES) for b in sorted(CHRONOS_RELEASES) if a != b])
def test_a_release_package_is_refused_under_another_release_id(model_id, foreign_id):
  foreign = CHRONOS_RELEASES[foreign_id]
  document = chronos_manifest(model_id)
  row = next(row for row in document["models"] if row["id"] == model_id)
  row.update(artifact_sha256=foreign.sha256, artifact_size=foreign.size, artifact_chunk_count=foreign.chunk_count)
  with pytest.raises(ModelError):
    validate_manifest(document)


def test_a_catalog_cached_by_the_previous_build_still_loads_offline():
  document = chronos_manifest("chronos")
  document["manifest_version"] = MANIFEST_VERSION - 1
  assert validate_manifest(document)["chronos"]["artifact_format"] == CHRONOS_FORMAT
  with pytest.raises(ModelError):
    validate_manifest(document, online=True)
  document["manifest_version"] = MANIFEST_VERSION - 2
  assert validate_manifest(document)["chronos"]["artifact_format"] == CHRONOS_FORMAT
  document["manifest_version"] = MANIFEST_VERSION - 3
  with pytest.raises(ModelError):
    validate_manifest(document)


def test_road_context_preserves_track_order_and_padding():
  import numpy as np
  from openpilot.starpilot.models.road_context import MAX_TRACKS, ROAD_CONTEXT_WIDTH, pack_road_context

  packed = pack_road_context([30., np.nan], [[50., 50., 1.], [150., 10., 20.]],
                             [[2., -3., 15.], [0., 0., 0.]], [[30., -30., 0.], [0., np.inf, 0.]],
                             [[np.nan, 1., 0.], [0., 0., -2.]])
  expected = np.zeros((2, ROAD_CONTEXT_WIDTH), dtype=np.float32)
  expected[0, :12] = [1., 1., .5, .2, 1., 0., 1., .5, -.3, -1., 1., 1.]
  expected[1, 2:7] = [.2, 0., 0., -2., 1.]
  np.testing.assert_array_equal(packed, expected)
  empty = pack_road_context([30.], [], [], [], [])
  np.testing.assert_array_equal(empty[:, :2], [[1., 1.]])
  assert not empty[:, 2:].any()
  distances = np.arange(MAX_TRACKS + 2, 0, -1)
  zeros = np.zeros_like(distances)
  full = pack_road_context([0.], distances, zeros, zeros, zeros)
  np.testing.assert_array_equal(full[0, 2::5], np.arange(1, MAX_TRACKS + 1, dtype=np.float32) / 100.)


@pytest.mark.parametrize("enabled", [False, True])
def test_chronos_raw_predictions(monkeypatch, enabled):
  """The publisher expects unmodified, stable logits when diagnostics are on."""
  from types import SimpleNamespace
  import numpy as np
  from openpilot.starpilot.models import chronos

  raw = np.arange(6, dtype=np.float32).reshape(1, -1)

  def parse(outputs):
    # As in the real parser, views could be normalized in place.
    outputs["plan"][:] = 0
    return outputs

  model = SimpleNamespace(outputs={"outputs": SimpleNamespace(numpy=lambda: raw)},
                          state={}, host=None, plan=SimpleNamespace(run=lambda *_: None),
                          output_slices={"plan": slice(1, 5)}, parser=SimpleNamespace(parse_outputs=parse))
  monkeypatch.setattr(chronos, "SEND_RAW_PRED", enabled)
  result = chronos.ChronosModelState._infer(model, None, None)
  np.testing.assert_array_equal(result["plan"], np.zeros((1, 4), dtype=np.float32))
  assert ("raw_pred" in result) == enabled
  if enabled:
    raw.fill(13)  # The next inference may reuse device output storage.
    np.testing.assert_array_equal(result["raw_pred"], np.arange(6, dtype=np.float32))
