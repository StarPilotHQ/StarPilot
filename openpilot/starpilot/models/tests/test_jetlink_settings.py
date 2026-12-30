"""Jetlink connection choices do not change the local model catalog."""
from types import SimpleNamespace
import io
import json
import tempfile
from pathlib import Path
from unittest import mock
import unittest

from jetlink.openpilot import Status
from openpilot.starpilot.models.catalog import CATALOG_PATH
from openpilot.starpilot.models.jetlink_settings import JetlinkSettings
from openpilot.starpilot.models.manager import ModelError, ModelManager, preferences

ONNX = "d" * 64


class MemoryParams:
  def __init__(self):
    self.values: dict[str, int | dict[str, str]] = {"JetlinkMode": 0, "JetlinkChargePhone": False}

  def get(self, key):
    return self.values.get(key)

  def get_bool(self, key):
    return self.values.get(key) is True

  def put(self, key, value, *, block):
    assert block
    self.values[key] = value

  put_bool = put

  def remove(self, key):
    self.values.pop(key, None)


class TestJetlinkSettings(unittest.TestCase):
  def setUp(self):
    self.params = MemoryParams()
    self.chestnut = False
    self.device = "tizi"
    self.status = Status(enabled=True, mode="usb", transport="USB", present=True, port=None, ready=True, reason=None,
                         progress={"stage": "ready"}, model="remote", default_model="remote")
    self.owner = JetlinkSettings(params=self.params, device_type=lambda: self.device,
                                chestnut=lambda: self.chestnut, link=lambda: SimpleNamespace(status=lambda: self.status))

  def test_prepared_is_not_execution(self):
    self.owner.configure({"mode": "usb"})
    view = self.owner.snapshot()
    self.assertEqual(view["state"], "prepared")
    self.assertTrue(view["prepared"])
    self.assertFalse(view["active"])
    self.assertIsNone(view["activeArtifactSha256"])
    prepared = self.status
    self.status = prepared._replace(running="running", active=True, running_sha256="b" * 64, running_checkpoint="ckpt")
    view = self.owner.snapshot()
    self.assertEqual((view["state"], view["runtimeState"], view["active"]), ("active", "running", True))
    self.assertEqual((view["activeArtifactSha256"], view["activeCheckpoint"]), ("b" * 64, "ckpt"))
    # jetlink's phases, in Galaxy's words where they differ
    for running, state in (("ready", "waiting for disengagement"), ("retrying", "fallback / reconnecting")):
      self.status = prepared._replace(running=running)
      self.assertEqual(self.owner.snapshot()["state"], state)
    self.status = prepared._replace(ready=False, progress={"stage": "download", "msg": "Downloading"})
    self.assertEqual((self.owner.snapshot()["state"], self.owner.snapshot()["progress"]), ("preparing", "Downloading"))
    self.status = prepared._replace(reason="no gadget")
    self.assertEqual((self.owner.snapshot()["state"], self.owner.snapshot()["reason"]), ("unavailable", "no gadget"))

  def test_the_commas_own_download_is_the_progress(self):
    self.owner.configure({"mode": "usb"})
    waiting = self.status._replace(ready=False, progress={"stage": "waiting", "frac": 0., "msg": "the comma downloads it", "code": "waiting_for_host"})
    fetch = {"state": "downloading", "pid": 1, "oid": ONNX, "name": "remote", "got": 100 << 20, "total": 400 << 20, "speed": 5e6}
    self.status = waiting._replace(fetch=fetch)
    view = self.owner.snapshot()
    self.assertEqual(view["progress"], "downloading 100 of 400 MB")
    self.assertEqual(view["progressDetail"], {"code": "downloading", "frac": .25, "msg": view["progress"], "args": {"got_mb": 100, "total_mb": 400}})
    for state, code in (("verifying", "downloading"), ("retrying", "download_stalled"), ("offline", "offline"),
                        ("failed", "download_failed"), ("new state", "download_failed")):
      self.status = waiting._replace(fetch={**fetch, "state": state})
      self.assertEqual(self.owner.snapshot()["progressDetail"]["code"], code)
    # what the link does with the model comes first
    building = {"stage": "build", "frac": .4, "msg": "about 2 min left", "code": "build"}
    self.status = waiting._replace(progress=building, fetch=fetch)
    self.assertEqual(self.owner.snapshot()["progress"], "about 2 min left")
    self.status = waiting
    self.assertEqual(self.owner.snapshot()["progress"], "the comma downloads it")

  def test_wifi_shows_and_is_never_offered(self):
    # set over SSH only: Galaxy reads it, and may turn it off
    self.params.values["JetlinkMode"] = 3
    self.status = self.status._replace(mode="wifi", present=False, running="running", active=True)
    view = self.owner.snapshot()
    self.assertEqual((view["mode"], view["state"], view["active"]), ("wifi", "active", True))
    self.assertTrue(self.owner.chooses_big(view))
    with self.assertRaisesRegex(ValueError, "Choose Off, USB, or iPhone"):
      self.owner.configure({"mode": "wifi"})
    self.owner.configure({"mode": "off"})
    self.assertEqual(self.params.values["JetlinkMode"], 0)

  def test_exact_choices_and_conflicts(self):
    for payload in ({"mode": 1}, {"mode": "other"}, {"chargePhone": 1}, {"unknown": True}):
      with self.assertRaises(ValueError):
        self.owner.configure(payload)
    self.chestnut = True
    with self.assertRaisesRegex(ValueError, "Chestnut"):
      self.owner.configure({"mode": "usb"})
    self.owner.configure({"mode": "off"})
    self.chestnut = False
    self.device = "pc"
    with self.assertRaisesRegex(ValueError, "requires a comma"):
      self.owner.configure({"mode": "ios"})
    self.owner.configure({"mode": "off"})
    self.device = "mici"
    self.owner.configure({"mode": "ios", "chargePhone": True})
    self.assertEqual(self.params.values, {"JetlinkMode": 2, "JetlinkChargePhone": True})

  def test_manager_parked_guard_and_catalog_preserved(self):
    with tempfile.TemporaryDirectory() as tmp:
      parked = [True]
      manager = ModelManager(root=Path(tmp), parked=lambda: parked[0], gpu_present=lambda: False, jetlink=self.owner)
      before = preferences(Path(tmp))
      manager.action("jetlink", {"mode": "usb"})
      self.assertEqual(preferences(Path(tmp)), before)
      parked[0] = False
      with self.assertRaisesRegex(ValueError, "vehicle off"):
        manager.action("jetlink", {"mode": "off"})
      self.assertEqual(self.params.values["JetlinkMode"], 1)

  def manager_with_onnx(self, tmp):
    """A catalog whose Lebowski names the ONNX it was built from and whose TT Driving does not, as the downloaded
    manifest does for the newer models."""
    catalog = json.loads(CATALOG_PATH.read_text())
    catalog["models"] = [{**m, "source_sha256": {"lebowski3_driving_supercombo.onnx": ONNX}} if m["id"] == "lebowski3" else m
                         for m in catalog["models"] if m["id"] in ("lebowski3", "tt-driving")]
    (Path(tmp) / "catalog.json").write_text(json.dumps(catalog))
    return ModelManager(root=Path(tmp), parked=lambda: True, gpu_present=lambda: False, jetlink=self.owner)

  def manager_with_index(self, tmp):
    """A Jetlink index with a model listed from a guessed match, which Galaxy must leave out."""
    root, guessed, extra = Path(tmp), "1" * 64, "2" * 64
    (root / "jetlink").mkdir()
    (root / "jetlink" / "index.json").write_text(json.dumps({
      "onnx": {ONNX: {"size": 100}, guessed: {"size": 300}, extra: {"size": 400}},
      "refs": {"a" * 40: {"method": "weights", "oid": ONNX}, "f" * 40: {"method": "message", "ambiguous": True, "oid": guessed}},
      "models": [{"name": "Lebowski Model (July 01, 2026)", "oid": ONNX, "ref": "a" * 40, "size": 100, "build_time": "2026-07-01T00:00:00Z"},
                 {"name": "Guessed Model", "oid": guessed, "ref": "f" * 40, "size": 300},
                 {"name": "Extra Model", "oid": extra, "ref": "9" * 40, "size": 400}]}))
    (root / "jetlink" / f"{ONNX[:16]}.onnx").write_bytes(b"x" * 100)
    return ModelManager(root=root, parked=lambda: True, gpu_present=lambda: False, jetlink=self.owner)

  def test_jetson_list_is_jetlinks_own(self):
    with tempfile.TemporaryDirectory() as tmp:
      manager = self.manager_with_index(tmp)
      self.owner.configure({"mode": "usb"})
      self.params.values["JetlinkSpec"] = {"sha256": "2" * 64}
      view = manager.snapshot()
      self.assertTrue(view["jetlinkBig"])
      self.assertEqual(view["bigTarget"], "jetlink")
      jetson = {m["value"]: m for m in view["jetsonModels"]}
      self.assertEqual(list(jetson), ["jetlink:" + ONNX[:16], "jetlink:" + "2" * 16])
      lebowski = jetson["jetlink:" + ONNX[:16]]
      self.assertEqual((lebowski["label"], lebowski["selectable"], lebowski["chestnut"]), ("Lebowski", True, False))
      self.assertEqual(lebowski["jetson"], {"sha256": ONNX, "size": 100, "where": "comma"})
      self.assertEqual(jetson["jetlink:" + "2" * 16]["jetson"]["where"], "jetson")
      # catalog rows are Chestnut's: under Jetlink none is picked for the Jetson
      self.assertFalse(any(m["selectable"] for m in view["models"] if m["requiresGpu"]))
      self.assertFalse(any("jetson" in m for m in view["models"]))
      self.assertEqual((view["activeBigModel"], view["bigNoneLabel"]), ("", "Jetlink app's choice"))
      # no download: Jetlink's host fetches the ONNX itself
      manager.action("active", {"profile": "big", "model": "jetlink:" + ONNX[:16]})
      self.assertEqual(self.params.values["JetlinkModel"], {"sha256": ONNX, "displayName": "Lebowski", "ref": "a" * 40})
      self.assertEqual(manager.snapshot()["activeBigModel"], "jetlink:" + ONNX[:16])
      self.assertEqual(preferences(Path(tmp))["big"], "")
      with self.assertRaisesRegex(ModelError, "choose one under Jetson"):
        manager.action("active", {"profile": "big", "model": "lebowski3"})
      # a newer choice made in the Jetlink app, which jetlink writes back: shown as the app's when not listed
      self.params.values["JetlinkModel"] = {"sha256": "c" * 64, "ref": "b" * 40, "displayName": "Cinque Terre V3 Model"}
      view = manager.snapshot()
      self.assertEqual((view["activeBigModel"], view["bigNoneLabel"]), ("", "Cinque Terre V3 Model · from the Jetlink app"))
      # none leaves it to the Jetlink app
      manager.action("active", {"profile": "big", "model": ""})
      self.assertNotIn("JetlinkModel", self.params.values)

      self.owner.configure({"mode": "off"})
      view = manager.snapshot()
      self.assertEqual(view["bigTarget"], "none")
      self.assertFalse(any(m["selectable"] for m in view["jetsonModels"]))
      with self.assertRaisesRegex(ModelError, "does not match"):
        manager.action("active", {"profile": "big", "model": "jetlink:" + ONNX[:16]})

  def test_jetson_models_can_be_favorites(self):
    with tempfile.TemporaryDirectory() as tmp:
      manager = self.manager_with_index(tmp)
      lebowski = "jetlink:" + ONNX[:16]
      manager.action("preferences", {"userFavorites": [lebowski]})
      view = manager.snapshot()
      self.assertEqual(view["userFavorites"], [lebowski])
      self.assertTrue(next(m for m in view["jetsonModels"] if m["value"] == lebowski)["userFavorite"])
      # the randomizer's exclusions stay the catalog's
      with self.assertRaises(ModelError):
        manager.action("preferences", {"blacklistedModels": [lebowski]})

  def test_without_an_index_the_jetson_list_is_empty(self):
    with tempfile.TemporaryDirectory() as tmp:
      manager = ModelManager(root=Path(tmp), parked=lambda: True, gpu_present=lambda: False, jetlink=self.owner)
      self.owner.configure({"mode": "usb"})
      self.assertEqual(manager.snapshot()["jetsonModels"], [])

  def test_without_jetlink_active_big_is_chestnuts(self):
    with tempfile.TemporaryDirectory() as tmp:
      manager = self.manager_with_onnx(tmp)
      view = manager.snapshot()
      self.assertFalse(view["jetlinkBig"])
      self.assertFalse(next(m for m in view["models"] if m["value"] == "lebowski3")["selectable"])
      with self.assertRaisesRegex(ModelError, "Download and verify"):
        manager.action("active", {"profile": "big", "model": "lebowski3"})
      self.owner.configure({"mode": "usb"})
      self.chestnut = True
      self.assertFalse(manager.snapshot()["jetlinkBig"])
      with self.assertRaisesRegex(ModelError, "Download and verify"):
        manager.action("active", {"profile": "big", "model": "lebowski3"})
      self.assertNotIn("JetlinkModel", self.params.values)

  def test_refresh_initializes_jetlink_owner_before_checking_chooses_big(self):
    from jetlink.registry.index import INDEX_URL
    from openpilot.starpilot.models.catalog import MANIFEST_VERSION
    index_body = json.dumps({
      "schema": 1,
      "onnx": {ONNX: {"size": 100}},
      "refs": {"a" * 40: {"method": "weights", "oid": ONNX, "size": 100}},
      "models": [{"name": "Fairy Tale Model v1.1 (November 20, 2026)", "oid": ONNX, "ref": "a" * 40, "size": 100}],
    }).encode()
    catalog_body = json.dumps({**json.loads(CATALOG_PATH.read_text()), "manifest_version": MANIFEST_VERSION}).encode()

    class Response:
      def __init__(self, body):
        self._body = body
      def __enter__(self):
        return self
      def __exit__(self, *args):
        return False
      def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]

    requested = []
    def opener(url, timeout=0):
      requested.append(url)
      return Response(index_body if url == INDEX_URL else catalog_body)

    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      manager = ModelManager(root=root, parked=lambda: True, gpu_present=lambda: False, opener=opener)
      with mock.patch("openpilot.starpilot.models.jetlink_settings.JetlinkSettings", return_value=self.owner):
        manager._refresh()
        self.assertNotIn(INDEX_URL, requested)
        self.assertFalse((root / "jetlink" / "index.json").exists())

        self.owner.configure({"mode": "usb"})
        manager.jetlink = None
        manager._refresh()
        self.assertIn(INDEX_URL, requested)
        self.assertTrue((root / "jetlink" / "index.json").exists())
        self.assertEqual([m["sha256"] for m in manager.jetlink_catalog.models()], [ONNX])

  def test_failed_index_refresh_keeps_the_list_and_still_updates_the_catalog(self):
    from http.client import IncompleteRead
    from jetlink.registry.index import INDEX_URL
    from openpilot.starpilot.models.catalog import MANIFEST_VERSION
    from openpilot.starpilot.models.jetlink_catalog import MAX_INDEX
    index = {"schema": 1, "models": [{"name": "Fairy Tale Model v1.1", "oid": ONNX, "ref": "a" * 40, "size": 100}]}
    good = json.dumps(index).encode()
    catalog_body = json.dumps({**json.loads(CATALOG_PATH.read_text()), "manifest_version": MANIFEST_VERSION}).encode()
    served: list[bytes | Exception] = [good]

    def opener(url, timeout=0):
      body = served[0] if url == INDEX_URL else catalog_body
      if isinstance(body, Exception):
        raise body
      return io.BytesIO(body)

    self.owner.configure({"mode": "usb"})
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      manager = ModelManager(root=root, parked=lambda: True, gpu_present=lambda: False, opener=opener, jetlink=self.owner)
      manager._refresh()
      path = root / "jetlink" / "index.json"
      saved = path.stat().st_mtime_ns
      oversized = json.dumps({**index, "pad": "x" * MAX_INDEX}).encode()
      for body in (good, OSError("offline"), IncompleteRead(b""), b"{", b'{"schema": 9}', oversized):
        with self.subTest(body=repr(body)[:40]):
          served[0] = body
          (root / "catalog.json").unlink()
          manager._refresh()
          self.assertEqual(path.stat().st_mtime_ns, saved)
          self.assertEqual([m["sha256"] for m in manager.jetlink_catalog.models()], [ONNX])
          self.assertTrue((root / "catalog.json").is_file())


class TestJetsonVersions(unittest.TestCase):
  def test_version_by_onnx_then_name(self):
    from openpilot.starpilot.models.jetlink_catalog import catalog_versions, name_key
    entries = {"tt": {"name": "Train Track 👀📡", "version": "v16", "uses_external_gpu": True, "source_sha256": {"tt.onnx": "3" * 64}},
               "ft": {"name": "Fairy Tale V1.1", "version": "v16", "uses_external_gpu": True},
               "small": {"name": "Impala", "version": "v9"},
               "a": {"name": "Twin", "version": "v15", "uses_external_gpu": True}, "b": {"name": "Twin", "version": "v16", "uses_external_gpu": True}}
    by_sha, by_name = catalog_versions(entries)
    self.assertEqual(by_sha, {"3" * 64: "v16"})
    self.assertEqual(name_key("Fairy Tale Model v1.1"), name_key("Fairy Tale V1.1"))
    self.assertEqual(by_name.get(name_key("Fairy Tale Model v1.1")), "v16")
    self.assertNotIn("impala", by_name)
    self.assertIsNone(by_name["twin"])
