import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from openpilot.starpilot import zerog as runtime
from openpilot.starpilot.galaxy import zerog as zg, zerog_trust as trust
from openpilot.starpilot.software import zerog_native as native, zerog_compat as compat


class TestNativePorts(TestCase):
  def setUp(self):
    tmp = TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    self.source = zg.load_catalog(self.root, "default")
    self.port = dict(zg.lookup(self.source["packages"], "dodge-intrepid"), source=self.source["id"], kind="Port", assets={},
                     commit=self.source["commit"], enabled=True, pictures=[])
    self.rule = native.approval(self.port)
    self.port["tree"] = self.rule["opendbc"]

  def save(self, item, meta):
    native.write_state(self.root, {"sources": ["default"], "installed": [item], "active": {}, "native": meta})

  def slot(self, data):
    folder = self.root / "pending"
    folder.mkdir()
    (folder / "values.py").write_text(data)
    slot = native.tree_digest(folder)
    dest = self.root / "ports" / slot
    dest.parent.mkdir(exist_ok=True)
    folder.rename(dest)
    return dict(self.port, slot=slot), dest

  def test_unconfirmed_boot_restores_previous_port_and_failed_integrity_uses_stock(self):
    good, old = self.slot("previous")
    candidate, new = self.slot("new")
    self.save(candidate, {"good": good})
    with mock.patch.object(compat, "local_reader", return_value=lambda *_: self.rule["opendbc"]):
      self.assertEqual(native.activate(self.root), new)
      native.confirm(self.root, "stale")
      self.assertEqual(native.activate(self.root), old)
      self.assertEqual(native.selected(runtime.read_state(self.root)), good)
      self.save(candidate, {"good": good})
      self.assertEqual(native.activate(self.root), new)
      native.confirm(self.root, candidate["slot"])
      self.assertEqual(native.activate(self.root), new)
      (new / "values.py").write_text("corruption")
      self.assertIsNone(native.activate(self.root))
      self.assertFalse(native.selected(runtime.read_state(self.root)))

  def test_approval_is_scoped_to_source_package_and_payload(self):
    for field in ["source", "version", "id", "manifest"]:
      self.assertIsNone(trust.approval({**self.port, field: "different"}))
    with self.assertRaisesRegex(ValueError, "approval"):
      native.stage(self.root, dict(self.port, manifest="changed"), None, lambda: True)

  def test_changed_port_or_missing_approval_blocks_update(self):
    item, _ = self.slot("approved")
    self.save(item, {"good": item})
    entries = trust.pins()
    def git(cmd, *args):
      if cmd == "ls-tree" and "-z" in args:
        return "".join("100644 blob " + sha + "\t" + key + "\0" for key, sha in self.port["requires"].items())
      if cmd == "ls-tree":
        return "100644 blob 123" if args[-1] != compat.BRAND else ""
      if cmd == "rev-parse":
        return self.rule["opendbc"] if args[-1].endswith(native.DBC) else "a" * 40
      return json.dumps(entries if args[-1].endswith(trust.LIST) else {"Port": 1})
    compat.check_revision(git, "HEAD", self.root)
    entries.clear()
    with self.assertRaisesRegex(ValueError, "incompatible"):
      compat.check_revision(git, "HEAD", self.root)

  def test_safe_mode_keeps_downloads_and_does_not_auto_enable(self):
    item, folder = self.slot("crash")
    self.save(item, {"trial": item["slot"]})
    runtime.request_safe_mode(self.root)
    self.assertIsNone(native.activate(self.root))
    page = zg.manage(None, lambda: True, lambda: None, self.root)
    self.assertTrue(page["safeMode"])
    self.assertFalse(page["installed"][0]["enabled"])
    page = zg.manage({"action": "leaveSafeMode", "revision": page["revision"]}, lambda: True, lambda: None, self.root)
    self.assertFalse(page["safeMode"])
    self.assertFalse(runtime.read_state(self.root)["installed"][0]["enabled"])
    self.assertTrue(folder.exists())

  def test_trusted_catalog_is_automatic_and_filters_sibling_packages(self):
    second = {"host": "gitlab", "project": "someone/examples", "branch": "main", "commit": "2" * 40}
    sample = {"id": "demo", "version": "1.0.0", "author": "Example", "name": "Demo", "description": "Demo",
              "files": [{"path": "theme.json", "size": 1, "sha256": "1" * 64}]}
    second["packages"] = {"demo": {"version": "1.0.0", "sha256": zg.digest(zg.encode(sample))}}
    def fetch(*_):
      return zg.encode({"format": 1, "name": "New", "modules": [sample, dict(sample, id="unlisted")]})
    page = zg.manage(None, lambda: True, lambda: None, self.root)
    zg.manage({"action": "reset", "revision": page["revision"]}, lambda: True, lambda: None, self.root)
    default = self.root / "defaults.json"
    extra = trust.compile_catalog([second], fetch)
    default.write_bytes(zg.encode({**zg.decode(trust.DEFAULT.read_bytes()), **extra}))
    with mock.patch.object(trust, "DEFAULT", default), mock.patch.object(trust, "pins", return_value=[second]):
      page = zg.manage(None, lambda: True, lambda: None, self.root)
      self.assertEqual(len(page["sources"]), 2)
      package, = page["sources"][1]["packages"]
      self.assertTrue(package["trusted"])
      self.assertEqual(package["id"], "demo")
      zg.manage({"action": "remove", "source": next(iter(extra)), "revision": page["revision"]}, lambda: True, lambda: None, self.root)
      self.assertEqual(len(zg.manage(None, lambda: True, lambda: None, self.root)["sources"]), 1)
    sample["files"][0]["sha256"] = "2" * 64
    with self.assertRaisesRegex(zg.Invalid, "changed"):
      trust.compile_catalog([second], fetch)

  def test_port_data_never_grants_itself_native_access(self):
    source = copy.deepcopy(self.source)
    source["id"] = "not-the-approved-source"
    default = self.root / "default.json"
    default.write_bytes(zg.encode({source["id"]: source}))
    with mock.patch.object(trust, "DEFAULT", default), mock.patch.object(native, "stage") as stage:
      page = zg.manage(None, lambda: True, lambda: None, self.root)
      req = {"action": "install", "id": "dodge-intrepid", "source": source["id"], "revision": page["revision"]}
      with self.assertRaisesRegex(zg.Invalid, "tracked"):
        zg.manage(req, lambda: True, lambda: None, self.root)
      stage.assert_not_called()

  def test_crash_screen_confirm_cancel_and_storage_failure(self):
    from openpilot.system.ui import text
    window = text.TextWindow.__new__(text.TextWindow)
    window._confirming = False
    window._original_text = "traceback"
    window._button = mock.Mock()
    window._safe = mock.Mock()
    window._show = mock.Mock()
    with mock.patch.object(text, "request_safe_mode") as save, mock.patch.object(text, "gui_app") as gui, \
         mock.patch.object(text, "PC", False), mock.patch.object(text, "HARDWARE") as hardware:
      window._on_safe()
      window._on_button_clicked()
      save.assert_not_called()
      window._on_safe()
      save.side_effect = OSError()
      window._on_safe()
      gui.request_close.assert_not_called()
      hardware.reboot.assert_not_called()
      save.side_effect = None
      window._on_safe()
      hardware.reboot.assert_called_once()

  def test_stuck_logo_recovers_even_without_a_renderable_window(self):
    self.save(self.slot("new")[0], {})
    token = runtime.start_attempt(self.root)
    with mock.patch.dict("os.environ", PARAMS_ROOT=str(self.root)):
      self.assertTrue(runtime.watch_start(self.root, token, timeout=0))
      (self.root / "d").mkdir()
      (self.root / "d/IsOnroad").write_bytes(b"1")
      self.assertFalse(runtime.watch_start(self.root, token, timeout=0))
    runtime.display_ready(self.root, "stale")
    self.assertTrue(runtime.pending(self.root, token))
    self.assertEqual(runtime.start_attempt(self.root), "")
    self.assertTrue(runtime.safe_mode(self.root))
    self.assertIsNone(native.activate(self.root))

  def test_display_success_and_existing_traceback_do_not_spawn_recovery(self):
    self.save(self.slot("good")[0], {})
    token = runtime.start_attempt(self.root)
    (self.root / "traceback").write_text(token)
    self.assertFalse(runtime.watch_start(self.root, token, timeout=0))
    runtime.display_ready(self.root, token)
    self.assertFalse(runtime.watch_start(self.root, token, timeout=0))
    self.assertTrue(runtime.start_attempt(self.root))
    self.assertFalse(runtime.safe_mode(self.root))

  def test_saved_catalog_cannot_mask_new_starter_approval(self):
    src = self.source
    stale = dict(src, commit="b" * 40, packages=[dict(src["packages"][0], id="mine")])
    sha = zg.digest(zg.encode(stale))
    (self.root / (sha + ".json")).write_bytes(zg.encode(stale))
    native.write_state(self.root, {"sources": [sha], "installed": [], "active": {}})
    source, = zg.manage(None, lambda: True, lambda: None, self.root)["sources"]
    self.assertFalse(zg.lookup(source["packages"], "mine")["trusted"])
    port = zg.lookup(source["packages"], "dodge-intrepid")
    self.assertEqual(port["kind"], "Port")
    self.assertEqual(port["commit"], src["commit"])

  def test_disabled_trial_keeps_running_files_until_restart(self):
    item, folder = self.slot("trial")
    state = {"installed": [], "sources": [], "native": {"trial": item["slot"]}, "active": {}}
    zg.clean(self.root, state)
    self.assertTrue(folder.is_dir())
    self.assertTrue(native.summary(state)["pending"])
    self.assertFalse(native.summary(state)["trial"])
    native.write_state(self.root, state)
    self.assertIsNone(native.activate(self.root))
    zg.clean(self.root, runtime.read_state(self.root))
    self.assertFalse(folder.exists())

  def test_module_settings_bound_to_running_port_and_restored_after_failed_update(self):
    good, old = self.slot("known")
    good["settings"] = [{"type": "toggle", "id": "badge", "default": False, "label": "Badge"}]
    self.save(good, {"good": good})
    def page(body=None):
      return zg.manage(body, lambda: True, lambda: None, self.root)
    page({"action": "setting", "id": good["id"], "source": good["source"], "key": "badge", "value": True, "revision": page()["revision"]})
    self.assertEqual(runtime.module_settings(good["id"], root=self.root), {})
    candidate, _ = self.slot("candidate")
    self.save(candidate, runtime.read_state(self.root)["native"])
    with mock.patch.object(compat, "local_reader", return_value=lambda *_: self.rule["opendbc"]):
      native.activate(self.root)
      self.assertEqual(native.activate(self.root), old)
    with mock.patch.dict("os.environ", STARPILOT_ZEROG_SLOT=good["slot"]):
      self.assertEqual(runtime.module_settings(good["id"], root=self.root), {"badge": True})

  def test_provider_requirement_applies_to_updates_and_rollback(self):
    from openpilot.starpilot.connect import provider
    cloud = self.root / "connect"
    self.enterContext(mock.patch.object(provider, "root_path", return_value=cloud))
    good, _ = self.slot("previous")
    candidate, _ = self.slot("new")
    good["requiredProvider"] = candidate["requiredProvider"] = "konik"
    self.save(candidate, {"good": good})
    def git(cmd, *args):
      if cmd == "ls-tree":
        return "100644 blob 123" if args[-1] != compat.BRAND else ""
      if cmd == "rev-parse":
        return self.rule["opendbc"] if args[-1].endswith(native.DBC) else "a" * 40
      return json.dumps({"Port": 1})
    with self.assertRaisesRegex(ValueError, "incompatible"):
      compat.check_revision(git, "HEAD", self.root)
    self.assertIn("cloud provider", compat.blocked(self.root, runtime.read_state(self.root))["conflicts"][0]["reason"])
    provider._write(cloud / "provider.json", {"active": "konik", "selected": "comma", "requestedBoot": "old"})
    with mock.patch.object(compat, "local_reader", return_value=git):
      self.assertIsNone(native.activate(self.root))
    self.assertIsNone(native.selected(runtime.read_state(self.root)))
