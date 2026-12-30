import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import URLError

from openpilot.starpilot.models.catalog import (
  ARTIFACT_ABI, CATALOG_PATH, COMPILER_REVISION, DEFAULT_SMALL, GENERATION, MANIFEST_VERSION, _cached_entries, catalog_identities, model_entries,
)
from openpilot.starpilot.models.chronos_plan import PLAN_FORMAT, ROAD_CONTEXT_FORMAT, WARP_PART_SIZES
from openpilot.starpilot.models.manager import (
  ModelError, ModelManager, artifact_path, catalog, native_selection, preferences, resolve_runtime, validate_manifest, verified_artifact,
)
from openpilot.starpilot.models.personality_inputs import personality_inputs
from openpilot.starpilot.models.zerog_models import path, sources

REPOSITORY = "https://huggingface.co/example/models/resolve/main"
SOURCE = f"{REPOSITORY}/{COMPILER_REVISION}"
OPTIONS = [{"id": "a", "name": "A", "value": [1, 0]}, {"id": "b", "name": "B", "value": [0, 1]}]


class ZeroGModelsTest(unittest.TestCase):
  def setUp(self):
    temp = tempfile.TemporaryDirectory()
    self.addCleanup(temp.cleanup)
    self.root = Path(temp.name)
    self.data, self.native = b"compiled test model", b"compiled plan for the bundled tinygrad"
    self.row = {"id": "test-one", "name": "Test One", "version": "v16", "artifact_format": ARTIFACT_ABI, "artifact_chunk_count": 0,
                "artifact_sha256": hashlib.sha256(self.data).hexdigest(), "artifact_size": len(self.data),
                "personality_inputs": [{"id": "long", "name": "Long", "input": "long_personality", "options": OPTIONS,
                                        "personalities": {"aggressive": "a", "standard": "b", "relaxed": "b"}}]}
    self.official = {**json.loads(CATALOG_PATH.read_text()), "manifest_version": MANIFEST_VERSION}
    self.header = {"generation": GENERATION, "compiler_revision": COMPILER_REVISION, "artifact_abi": ARTIFACT_ABI}
    self.lists: dict[str, object] = {SOURCE: {**self.header, "models": [self.row]}}
    self.active = {"models": [{"repository": REPOSITORY, "package": "Example"}]}
    for target, value in (("openpilot.starpilot.models.zerog_models.zerog.active", lambda: self.active),
                          ("openpilot.starpilot.models.manager.shutil.disk_usage", lambda _: SimpleNamespace(free=1024**3))):
      patcher = patch(target, value)
      patcher.start()
      self.addCleanup(patcher.stop)
    self.manager = ModelManager(root=self.root, parked=lambda: True, gpu_present=lambda: False, opener=self.request)
    self.addCleanup(self.manager.close)

  def request(self, url, timeout):
    if url.startswith("https://huggingface.co/buckets/"):
      return io.BytesIO(json.dumps(self.official).encode())
    if url.startswith(f"{SOURCE}/models/{GENERATION}/test-one/test-one_driving_"):
      data = self.native if url.endswith("_driving_native_tinygrad.pkl") else self.data
      if isinstance(data, Exception):
        raise data
      return io.BytesIO(data)
    source = url.removesuffix("/manifest.json")
    if source not in self.lists:
      raise URLError("offline")
    return io.BytesIO(json.dumps(self.lists[source]).encode())

  def act(self, action, **payload):
    self.manager.action(action, payload)
    if action != "active":
      self.manager.worker.join(5)
    return self.manager.snapshot()["progress"]

  def refresh(self):
    self.official["models"][0]["name"] += "."
    self.assertEqual(self.act("refresh_manifest"), "Catalog updated")
    self.assertIn(self.official["models"][0]["name"], {row["name"] for row in catalog(self.root).values()})
    return catalog(self.root)

  def select(self):
    self.refresh()
    self.assertEqual(self.act("download", model="test-one"), "Downloaded!")
    self.act("active", profile="small", model="test-one")
    self.assertEqual(preferences(self.root)["small"], "test-one")
    self.assertEqual({row["value"]: row["zerog"] for row in self.manager.snapshot()["models"] if row["zerog"]}, {"test-one": "Example"})

  def test_disabling_the_package_restores_the_default_without_a_refresh(self):
    self.select()
    self.assertEqual([entry.input for entry in personality_inputs("test-one", root=self.root)], ["long_personality"])
    entries, enabled, self.active = catalog(self.root), self.active, {}
    self.assertEqual(preferences(self.root)["small"], DEFAULT_SMALL)
    self.assertNotIn("test-one", model_entries(self.root))
    self.assertEqual(personality_inputs("test-one", root=self.root), ())
    self.assertIsNone(verified_artifact("test-one", entries, self.root))
    self.assertIsNone(self.manager._signature("test-one", entries["test-one"]))
    self.active = enabled
    self.assertEqual(preferences(self.root)["small"], "test-one")

  def test_unusable_lists_keep_the_last_good_one_and_the_official_refresh(self):
    self.refresh()
    good = self.lists.pop(SOURCE)
    self.assertIn("test-one", self.refresh())
    for bad in ([], {**good, "models": None}, {**good, "models": [{"id": "test-two"}]}, {**good, "compiler_revision": "0" * 40},
                {**good, "models": [{**self.row, "id": f"test-{index}"} for index in range(200)]},
                {**good, "manifest_version": MANIFEST_VERSION, "models": [
                  {**self.row, "id": "test-two", "artifact_format": ROAD_CONTEXT_FORMAT, "artifact_size": sum(WARP_PART_SIZES) + 1}]}):
      self.lists[SOURCE] = bad
      self.assertEqual([mid for mid in self.refresh() if mid.startswith("test-")], ["test-one"])
    self.lists[SOURCE] = {**good, "models": []}
    self.assertNotIn("test-one", self.refresh())

  def test_packages_are_independent_and_official_models_win(self):
    known = next(row for row in self.official["models"] if row["id"] == "gwm8223")
    other = "https://raw.githubusercontent.com/example/models/main"
    self.active["models"].append({"repository": other, "package": "Other"})
    self.lists[f"{other}/{COMPILER_REVISION}"] = {**self.header, "models": [
      {**self.row, "name": "Copy"}, {**self.row, "id": "test-two", "name": "Test Two"},
      {**self.row, "id": "gwm8223", "name": "Impostor", "version": known["version"]}]}
    rows = self.refresh()
    self.assertEqual([rows[mid]["name"] for mid in ("test-one", "test-two", "gwm8223")], ["Test One", "Test Two", known["name"]])
    self.assertEqual([row["id"] for row in json.loads(path(self.root).read_text())["models"]], ["test-one", "test-two"])
    self.active = {"models": [{"repository": other, "package": "Other"}]}
    self.assertNotIn("test-one", catalog(self.root))
    self.assertIn("test-two", catalog(self.root))

  def test_external_gpu_builds_come_from_the_package(self):
    artifact = {key: value for key, value in self.row.items() if key.startswith("artifact_")}
    self.row.update(model_lab_eligible=True, accelerator_artifacts={
      "amd": {**artifact, "execution_device": "AMD", "compiler_revision": COMPILER_REVISION}})
    self.refresh()
    self.assertEqual(self.act("download", model="test-one", variant="amd"), "Downloaded!")

  def native_artifact(self):
    return {"artifact_format": PLAN_FORMAT, "artifact_sha256": hashlib.sha256(self.native).hexdigest(), "artifact_size": len(self.native),
            "artifact_chunk_count": 0}

  def test_native_build_downloads_alongside_the_standard_one(self):
    self.row["native_artifact"] = self.native_artifact()
    self.select()
    standard, native = (artifact_path("test-one", self.root, variant) for variant in ("standard", "native"))
    self.assertEqual(next(row for row in self.manager.snapshot()["models"] if row["value"] == "test-one")["artifactSize"],
                     len(self.data) + len(self.native))
    self.assertEqual((standard.read_bytes(), native.read_bytes()), (self.data, self.native))
    selected = native_selection("test-one", self.root)
    self.assertEqual((selected.small_path, selected.small_version, selected.small_sha256), (native, "v16", hashlib.sha256(self.native).hexdigest()))
    self.assertEqual(resolve_runtime(False, root=self.root).small_path, standard)
    native.write_bytes(self.native[::-1])
    self.assertIsNone(native_selection("test-one", self.root))
    self.act("active", profile="small", model=DEFAULT_SMALL)
    self.manager.action("delete", {"model": "test-one"})
    self.assertFalse(standard.exists() or native.exists())

  def test_failed_native_download_still_installs_the_ordinary_build(self):
    self.row["native_artifact"] = self.native_artifact()
    self.refresh()
    standard, native = (artifact_path("test-one", self.root, variant) for variant in ("standard", "native"))
    good = self.native
    for self.native in (good[::-1], URLError("not uploaded")):
      with self.subTest(native=self.native):
        self.assertEqual(self.act("download", model="test-one"), "Downloaded! The native build failed for Test One, so the ordinary one will run.")
        self.assertEqual((standard.read_bytes(), native.exists()), (self.data, False))
        self.assertIsNone(native_selection("test-one", self.root))
        standard.unlink()
    self.native = good
    self.assertEqual(self.act("download", model="test-one"), "Downloaded!")
    self.assertTrue(standard.exists() and native.exists())

  def test_cancelling_during_the_native_download_stops_the_whole_job(self):
    self.row["native_artifact"] = self.native_artifact()
    self.refresh()
    opener = self.manager.opener

    def cancelling(url, timeout):
      if url.endswith("_driving_native_tinygrad.pkl"):
        self.manager.action("cancel", {})
      return opener(url, timeout)

    self.manager.opener = cancelling
    self.assertEqual(self.act("download", model="test-one"), "Download cancelled")
    self.assertFalse(list(self.root.rglob("*.pkl")))

  def test_model_without_a_native_build_has_no_native_selection(self):
    self.select()
    self.assertIsNone(native_selection("test-one", self.root))

  def test_native_build_must_be_complete_and_beside_an_on_device_build(self):
    valid = self.native_artifact()
    without = {key: value for key, value in self.row.items() if not key.startswith("artifact_")}
    rows = [{**self.row, "native_artifact": native} for native in (
      None, [], {}, {**valid, "artifact_format": ARTIFACT_ABI}, {**valid, "artifact_sha256": "bad"}, {**valid, "artifact_size": 0},
      {**valid, "min_runner_revision": 2}, {**valid, "unknown": True})]
    rows += [{**self.row, "artifact_format": PLAN_FORMAT}, {**without, "native_artifact": valid},
             {**self.row, "uses_external_gpu": True, "native_artifact": valid},
             {**self.row, "runtime_artifacts": [{**valid, "min_runner_revision": 2}]}]
    validate_manifest({**self.header, "models": [{**self.row, "native_artifact": valid}]})
    for row in rows:
      with self.subTest(row=row), self.assertRaises(ModelError):
        validate_manifest({**self.header, "models": [row]})

  def test_damaged_state_lists_no_packages(self):
    for damaged in (5, [5], "models", [{}], [None]):
      self.active = {"models": damaged}
      self.assertEqual(sources(), ())
      self.assertIn(DEFAULT_SMALL, catalog(self.root))

  def test_cached_entries_match_the_packages_they_were_cached_for(self):
    self.refresh()
    identities = catalog_identities(self.root)
    self.active = {}
    _cached_entries.cache_clear()
    self.assertIn("test-one", _cached_entries(self.root, identities))
    self.assertNotIn("test-one", model_entries(self.root))

  def test_enabling_a_package_refreshes_the_list_at_once(self):
    self.manager.refresh_catalog = True
    enabled = self.active
    for self.active, listed in (({}, False), (enabled, True)):
      self.manager.snapshot()
      self.manager.worker.join(5)
      self.assertEqual("test-one" in catalog(self.root), listed)


if __name__ == "__main__":
  unittest.main()
