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
    manifest = json.loads((Path(__file__).parent / "fixtures/legacy_port.json").read_bytes())
    self.legacy = zg.package(self.source, manifest, declaration=False)
    self.port = dict(self.legacy, source=self.source["id"], kind="Port", assets={},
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

  def test_boot_skips_inactive_packages_but_retires_old_rollback_state(self):
    item, _ = self.slot("inactive")
    self.save(dict(item, enabled=False), {})
    with mock.patch.object(native, "activate") as activate:
      self.assertEqual(runtime.boot(self.root), "")
      self.assertFalse((self.root / "starting").exists())
      activate.assert_not_called()
    self.save(dict(item, enabled=False), {"good": item})
    self.assertEqual(runtime.boot(self.root), "")
    self.assertNotIn("good", runtime.read_state(self.root)["native"])

  def test_boot_returns_only_the_verified_slot_and_recovers_an_interrupted_trial(self):
    previous, old = self.slot("previous")
    candidate, new = self.slot("new")
    self.save(candidate, {"good": previous})
    with mock.patch.object(compat, "local_reader", return_value=lambda *_: self.rule["opendbc"]):
      first, *selection = runtime.boot(self.root).split()
      self.assertTrue(runtime.pending(self.root, first))
      self.assertEqual(selection, [new.name, "release", "overlay"])
      second, *selection = runtime.boot(self.root).split()
      self.assertNotEqual(first, second)
      self.assertEqual(selection, [old.name, "release", "overlay"])
      runtime.display_ready(self.root, first)
      self.assertTrue(runtime.pending(self.root, second))
      runtime.display_ready(self.root, second)
      self.assertFalse(runtime.pending(self.root, second))
      self.assertFalse(runtime.safe_mode(self.root))

  def test_boot_does_not_arm_when_the_updater_holds_the_lock(self):
    self.save(self.slot("waiting")[0], {})
    with compat.exclusive(ValueError), self.assertRaisesRegex(ValueError, "updating"):
      runtime.boot(self.root)
    self.assertFalse((self.root / "starting").exists())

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
    target = dict(self.port["requires"])
    for path, pin in self.rule.get("appendOnly", {}).items():
      target[path] = pin["onto"]
    def git(cmd, *args):
      if cmd == "ls-tree" and "-z" in args:
        return "".join("100644 blob " + sha + "\t" + key + "\0" for key, sha in target.items())
      if cmd == "ls-tree":
        return "100644 blob 123" if args[-1] != compat.BRAND else ""
      if cmd == "rev-parse":
        return self.rule["opendbc"] if args[-1].endswith(native.DBC) else "a" * 40
      return json.dumps(entries if args[-1].endswith(trust.LIST) else {"Port": 1})
    compat.check_revision(git, "HEAD", self.root)
    for path in self.rule.get("appendOnly", {}):
      original = target[path]
      target[path] = self.port["requires"][path]
      with self.assertRaisesRegex(ValueError, "incompatible"):
        compat.check_revision(git, "HEAD", self.root)
      target[path] = original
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
    sample = {"id": "demo", "experimental": False, "version": "1.0.0", "author": "Example", "name": "Demo", "description": "Demo",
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

  def test_retired_port_stays_approved_for_existing_installs_only(self):
    entries = trust.pins()
    self.assertTrue(trust.approval(self.port, entries)["retired"])
    cached = dict(self.source, packages=[self.legacy])
    self.assertEqual(zg.listing(cached, {}, entries)["packages"], [])
    self.assertEqual(zg.listing(cached, {}, [])["packages"], [])
    entries[0]["packages"] = {self.port["id"]: trust.approval(self.port, entries)}
    self.assertEqual(trust.compile_catalog(entries, mock.Mock(side_effect=AssertionError)), {})
    item, _ = self.slot("installed")
    self.save(item, {"good": item})
    page = zg.manage(None, lambda: True, lambda: None, self.root)
    self.assertTrue(page["installed"][0]["enabled"])
    self.assertNotIn(item["id"], [pkg["id"] for source in page["sources"] for pkg in source["packages"]])

  def test_port_data_never_grants_itself_native_access(self):
    source = copy.deepcopy(self.source)
    source["packages"].append(self.legacy)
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
    # Simulate the release in which this port was still listed.
    entries = trust.pins()
    trust.approval(self.port, entries).pop("retired")
    default = self.root / "default.json"
    default.write_bytes(zg.encode({src["id"]: dict(src, packages=[self.legacy])}))
    with mock.patch.object(trust, "DEFAULT", default), mock.patch.object(trust, "pins", return_value=entries):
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

  def test_external_consent_and_source_boundary(self):
    manifest = dict(self.port, experimental=True, port={"platforms": self.rule["platforms"], "dashcam": True, "firmware": {}})
    native.validate_port(manifest)
    for path in ("panda/board/obj/panda.bin.signed", "panda/board/bootstub.c", "openpilot/system/manager/manager.py",
                 "opendbc_repo/opendbc/car/../__init__.py", "opendbc_repo/opendbc/safety/modes/defaults.h"):
      with self.assertRaises(ValueError):
        native.validate_port(dict(manifest, files=[{"path": path}]))
    with self.assertRaisesRegex(ValueError, "Local authorization"):
      native.approval(manifest)
    payload = {"experimental": True, "port": manifest["manifest"]}
    for body, local in [(payload, False), ({"experimental": True}, True), (dict(payload, port="old"), True)]:
      with self.assertRaises(zg.Invalid):
        zg.confirm_release(body, manifest, local)
    zg.confirm_release(payload, manifest, True)
    self.assertEqual(native.approval(dict(manifest, consent=payload["port"])), manifest["port"])

  def test_finished_preflight_still_cleans_up_its_process_group(self):
    with mock.patch.object(native.subprocess, "Popen") as start, mock.patch.object(native.os, "killpg") as kill:
      child = start.return_value.__enter__.return_value
      child.poll.return_value = child.returncode = 0
      native.run_child(["check"], self.root, {}, lambda: True, 1)
      self.assertTrue(start.call_args.kwargs["start_new_session"])
      kill.assert_called_once_with(child.pid, native.signal.SIGKILL)
      child.wait.assert_called_once()

  def test_safety_dependencies_are_pinned_to_the_release(self):
    url = "https://files.pythonhosted.org/packages/"
    def lockfile(origin, digest):
      return ("[[package]]\nname='pytest'\nwheels=[{url='" + origin + "pytest-none-any.whl',size=2,hash='sha256:" + digest + "'}]").encode()
    with mock.patch.object(zg, "download", return_value=b"no") as get:
      with mock.patch.object(native, "git", return_value=lockfile("https://invalid/", zg.digest(b"no"))), self.assertRaises(ValueError):
        native.safety_dependencies(self.root, "a"*40, self.root, lambda: True)
      get.assert_not_called()
      with mock.patch.object(native, "git", return_value=lockfile(url, zg.digest(b"ok"))), self.assertRaisesRegex(ValueError, "integrity"):
        native.safety_dependencies(self.root, "a"*40, self.root, lambda: True)
      self.assertFalse((self.root / "pytest.whl").exists())

  def test_external_requires_exact_update_and_handoff(self):
    item, _ = self.slot("external")
    item.update(port={"platforms": self.rule["platforms"], "dashcam": True, "firmware": {"panda_h7": "1"*64}},
                consent=item["manifest"], experimental=True, base="a"*40, requires={})
    self.save(item, {"good": item})
    api = {"Port": 1, "ExternalPort": 1}
    def git(cmd, *args):
      if cmd == "rev-parse":
        return args[-1].split("^")[0]
      if cmd == "ls-tree":
        return "100644 blob 123" if args[-1] != compat.BRAND else ""
      return json.dumps(api)
    # A firmware build alone needs the exact release, but no provider API.
    compat.check_revision(git, item["base"], self.root)
    item["outputLimits"] = True
    self.save(item, {"good": item})
    with self.assertRaisesRegex(ValueError, "incompatible"):
      compat.check_revision(git, item["base"], self.root)
    api["RequiredProvider"] = 1
    compat.check_revision(git, item["base"], self.root)
    del item["outputLimits"]
    self.save(item, {"good": item})
    with self.assertRaisesRegex(ValueError, "incompatible"):
      compat.check_revision(git, "b"*40, self.root)
    from openpilot.starpilot.software.zerog_firmware import handoff
    self.save(item, {"trial": item["slot"]})
    with mock.patch.dict("os.environ", STARPILOT_ZEROG_BOOT="1"*32):
      handoff(self.root, item["slot"], 2)
      with self.assertRaises(ValueError):
        native.confirm(self.root, item["slot"], 1)
      with mock.patch.dict("os.environ", STARPILOT_ZEROG_BOOT="2"*32), self.assertRaises(ValueError):
        native.confirm(self.root, item["slot"], 2)
      native.confirm(self.root, item["slot"], 2)
    self.assertEqual(runtime.read_state(self.root)["native"]["good"], item)

  def test_mixed_board_preflight_rejects_before_writing_and_verifies_every_board(self):
    from contextlib import nullcontext
    from openpilot.starpilot.panda_wake import FirmwareChoice
    from openpilot.starpilot.software.zerog_firmware import verify_boards
    panda = mock.Mock(HW_TYPE_DOS=b"\x06", HW_TYPE_RED_PANDA=b"\x07", HW_TYPE_TRES=b"\x09", HW_TYPE_CUATRO=b"\x0a")
    images = {}
    boards = {}
    serials = ["a"*24, "b"*24]
    choice = FirmwareChoice(gm=True, paired_f4=True)
    for i, app in enumerate(("panda.bin.signed", "panda_h7.bin.signed")):
      filename = choice.filename(app)
      raw = bytes([i+1])*256
      (self.root / filename).write_bytes(raw)
      images[filename.removesuffix(".bin.signed")] = zg.digest(raw)
      b = boards[serials[i]] = mock.Mock(bootstub=False)
      b.get_type.return_value = (panda.HW_TYPE_DOS, panda.HW_TYPE_RED_PANDA)[i]
      b.get_mcu_type.return_value.config.app_fn = app
      b.get_usb_serial.return_value = serials[i]
      b.get_packets_versions.return_value = (1, 2)
      b.health.return_value = dict.fromkeys(("faults", "fault_status", "heartbeat_disabled", "ignition_can", "ignition_line", "controls_allowed"), False)
      b.get_signature.return_value = b"0"*128
      b.flash.side_effect = lambda fn, code, board=b: setattr(board.get_signature, "return_value", code[-128:])
    def connect(serial, *, disable_checks):
      self.assertFalse(disable_checks)
      return nullcontext(boards[serial])
    panda.side_effect = connect
    panda.list.return_value = serials
    panda.get_signature_from_firmware.side_effect = lambda path: path.read_bytes()[-128:]
    def run():
      return verify_boards(panda, "tici", choice, images, self.root, (1, 2), lambda: True)
    first, second = boards.values()
    for key in ("faults", "ignition_line", "ignition_can", "controls_allowed", "heartbeat_disabled"):
      with mock.patch.dict(second.health.return_value, {key: True}), self.assertRaises(ValueError):
        run()
    with mock.patch.dict(images, {"panda_h7_remote": "e"*64}), self.assertRaises(ValueError):
      run()
    with mock.patch.object(second, "get_packets_versions", return_value=(1, 3)), self.assertRaises(ValueError):
      run()
    with mock.patch.object(second.get_mcu_type.return_value.config, "app_fn", "panda.bin.signed"), self.assertRaisesRegex(ValueError, "MCU"):
      run()
    first.flash.assert_not_called()
    second.flash.assert_not_called()
    flash = second.flash.side_effect
    second.flash.side_effect = OSError("interrupted")
    with self.assertRaises(OSError):
      run()
    second.flash.side_effect = flash
    expected = dict(zip(serials, ["panda_paired_remote.bin.signed", "panda_h7_remote.bin.signed"], strict=True))
    self.assertEqual(run(), expected)
    self.assertEqual(run(), expected)
    self.assertEqual(first.flash.call_count, 1)
    self.assertEqual(second.flash.call_count, 2)
    second.get_signature.return_value = b"bad"
    second.flash.side_effect = None
    with self.assertRaisesRegex(ValueError, "signature"):
      run()

  def test_controller_and_board_files_are_pinned_and_disclosed(self):
    app = native.BOARD_MAIN
    host = "openpilot/selfdrive/controls/controlsd.py"
    for name in (host, "openpilot/selfdrive/car/card.py", "openpilot/selfdrive/selfdrived/selfdrived.py",
                 "openpilot/selfdrive/controls/plannerd.py", "openpilot/selfdrive/controls/lib/longcontrol.py"):
      self.assertTrue(native.supported(name, False))
    for name in ("openpilot/selfdrive/__init__.py", "openpilot/selfdrive/controls/lib/__init__.py",
                 "openpilot/selfdrive/pandad/pandad.py", "panda/board/bootstub.c", "panda/board/drivers/can_common.h",
                 "panda/SConscript", "panda/board/obj/panda_h7.bin.signed"):
      self.assertFalse(native.supported(name, True))
    self.assertFalse(native.supported(app, False))
    files = [{"path": name, "size": 4, "sha256": "9"*64} for name in (app, host)]
    item = dict(self.port, experimental=True, files=files, requires={host: "a"*40},
                port={"platforms": self.rule["platforms"], "dashcam": True, "firmware": {"panda_h7": "f"*64}})
    with self.assertRaisesRegex(ValueError, "Pin each"):
      native.validate_port(item)
    item["requires"][app] = "b"*40
    package = zg.package(self.source, item)
    self.assertIn("Replaces shared driving code for all vehicles", package["changes"])
    self.assertIn("Changes Panda board startup", package["changes"])

  def test_board_startup_keeps_release_init_order_and_protected_sections(self):
    begin = b"  current_board->init();\n"
    end = b"  // init to SILENT and can silent\n"
    original = b"entry\n" + begin + b"  harness_init();\n" + end + b"watchdog\n"
    native.check_board_startup(original, original.replace(end, b"  /* added initialization */\n" + end))
    for changed in (original.replace(b"entry", b"changed"), original.replace(b"watchdog", b""), original.replace(begin, b""),
                    original.replace(begin + b"  harness_init();\n", b"  harness_init();\n" + begin)):
      with self.assertRaises(ValueError):
        native.check_board_startup(original, changed)

  def test_controller_uses_only_staged_overrides_in_a_fresh_process(self):
    import os
    import subprocess
    import sys
    folder = self.root / "openpilot/selfdrive/controls/lib"
    folder.mkdir(parents=True)
    (folder / "longcontrol.py").write_text("MARKER = 10")
    code = """
from pathlib import Path
from openpilot.selfdrive import use_controller_paths
use_controller_paths(Path.cwd())
from openpilot.selfdrive.controls.lib import longcontrol, drive_helpers
assert longcontrol.MARKER == 10
assert Path(longcontrol.__file__).resolve().is_relative_to(Path.cwd())
assert not Path(drive_helpers.__file__).resolve().is_relative_to(Path.cwd())
"""
    subprocess.run([sys.executable, "-B", "-c", code], cwd=self.root, check=True, timeout=20,
                   env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))

  def test_port_data_scopes_and_reader_errors(self):
    for root in ["opendbc_repo/opendbc/car/dodge/", "opendbc_repo/opendbc/dbc/", "openpilot/starpilot/car/dodge/"]:
      for name, content in [("calibration-v1.json", b'{"a":[1,2]}'), ("mapping.csv", b"key,value\nx,0\n"), ("model.toml", b"x=2")]:
        self.assertTrue(native.supported(root + name, False))
        native.validate_text(root + name, content)
    for bad in ("../secret.json", "openpilot/common/params.json", "openpilot/starpilot/car/dodge/../file.csv",
                "panda/board/table.json", "openpilot/starpilot/car/dodge/raw.bin"):
      self.assertFalse(native.supported(bad, True))
    for name, raw in [("a.json", b'{"a":2,"a":3}'), ("a.json", b"NaN"), ("b.toml", b"["), ("c.csv", b'"missing'),
                      ("c.csv", b"\xff"), ("a.py", b"if !"), ("d.h", b"\0")]:
      with self.assertRaisesRegex(ValueError, name):
        native.validate_text(name, raw)

  def test_external_firmware_wakes_internal_spi_panda_on_cold_boot(self):
    from openpilot.selfdrive.pandad import pandad as pandad_mod

    # Comma 4 (mici) cold boot: STM_RST_N holds SPI Panda asleep until reset_internal_panda() pulses it.
    events = []
    lists = [[], [], ["0123456789abcdef01234567"]]
    def fake_reset():
      events.append("reset")
    def fake_list():
      events.append("list")
      return lists.pop(0) if lists else ["0123456789abcdef01234567"]

    with (mock.patch.object(pandad_mod.HARDWARE, "get_device_type", return_value="mici"),
          mock.patch.object(pandad_mod.HARDWARE, "reset_internal_panda", side_effect=fake_reset),
          mock.patch.object(pandad_mod, "wait_for_internal_panda", return_value=True),
          mock.patch.object(pandad_mod.Panda, "list", return_value=["a" * 24]) as all_boards,
          mock.patch.object(pandad_mod.Panda, "spi_list", side_effect=fake_list),
          mock.patch.object(pandad_mod.PandaDFU, "list", return_value=[]),
          mock.patch.object(pandad_mod.time, "sleep")):
      self.assertTrue(pandad_mod.wake_internal_panda(timeout=1.0))
    all_boards.assert_not_called()
    self.assertEqual(events, ["reset", "list", "list", "list"])

    # Comma 3 (tici): reset_internal_panda() runs before wait_for_internal_panda() with no SPI poll loop.
    with (mock.patch.object(pandad_mod.HARDWARE, "get_device_type", return_value="tici"),
          mock.patch.object(pandad_mod.HARDWARE, "reset_internal_panda") as reset_mock,
          mock.patch.object(pandad_mod, "wait_for_internal_panda", return_value=True) as wait_mock,
          mock.patch.object(pandad_mod.Panda, "spi_list") as list_mock):
      self.assertTrue(pandad_mod.wake_internal_panda(timeout=1.0))
    reset_mock.assert_called_once()
    wait_mock.assert_called_once()
    list_mock.assert_not_called()

    # Silent SPI times out cleanly and fails closed; SIGINT stops promptly.
    clock = iter([0.0, 0.05, 0.2])
    with (mock.patch.object(pandad_mod.HARDWARE, "get_device_type", return_value="tizi"),
          mock.patch.object(pandad_mod.HARDWARE, "reset_internal_panda"),
          mock.patch.object(pandad_mod, "wait_for_internal_panda", return_value=True),
          mock.patch.object(pandad_mod.Panda, "spi_list", return_value=[]),
          mock.patch.object(pandad_mod.PandaDFU, "list", return_value=[]),
          mock.patch.object(pandad_mod.time, "monotonic", side_effect=clock),
          mock.patch.object(pandad_mod.time, "sleep")):
      self.assertFalse(pandad_mod.wake_internal_panda(timeout=0.1))

    with (mock.patch.object(pandad_mod.HARDWARE, "get_device_type", return_value="mici"),
          mock.patch.object(pandad_mod.HARDWARE, "reset_internal_panda"),
          mock.patch.object(pandad_mod, "wait_for_internal_panda", return_value=True)):
      self.assertFalse(pandad_mod.wake_internal_panda(timeout=1.0, running=lambda: False))

    with (mock.patch.object(pandad_mod.HARDWARE, "get_device_type", return_value="tizi"),
          mock.patch.object(pandad_mod.HARDWARE, "reset_internal_panda"),
          mock.patch.object(pandad_mod.Panda, "spi_list", return_value=[]),
          mock.patch.object(pandad_mod.PandaDFU, "list", return_value=["recovery"]),
          mock.patch.object(pandad_mod.time, "sleep", side_effect=AssertionError)):
      self.assertFalse(pandad_mod.wake_internal_panda())
