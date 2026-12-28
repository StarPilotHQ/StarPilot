import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from openpilot.starpilot import zerog as runtime
from openpilot.starpilot.galaxy import zerog as zg, zerog_source as source
from openpilot.starpilot.software import zerog_compat as compat, zerog_native as native, zerog_system as system


class TestSystemPackage(TestCase):
  def setUp(self):
    tmp = TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.dir = Path(tmp.name)
    self.root = self.dir / "state"
    self.root.mkdir()
    self.repo = self.dir / "repo"
    self.repo.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    self.enterContext(mock.patch.dict(os.environ, dict(env, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"), clear=True))
    self.enterContext(mock.patch.object(compat, "REPO", self.repo))
    self.name = "openpilot/common/params_keys.h"
    self.extra = "openpilot/cereal/custom.capnp"
    for path in (self.name, self.extra, "opendbc_repo/opendbc/car/values.py", "prebuilt", "prebuilt.json"):
      file = self.repo / path
      file.parent.mkdir(parents=True, exist_ok=True)
      file.write_text("original\n")
    source.git(self.repo, "init", "-q")
    source.git(self.repo, "add", ".")
    tree = source.git(self.repo, "write-tree").decode().strip()
    self.base = source.git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                           "commit-tree", tree, "-m", "Fixture").decode().strip()
    source.git(self.repo, "update-ref", "--no-deref", "HEAD", self.base)
    self.index = (self.repo / ".git/index").read_bytes()
    self.layer = self.dir / "layer"
    for name in (self.name, self.extra):
      file = self.layer / "files" / name
      file.parent.mkdir(parents=True, exist_ok=True)
      file.write_text("changed\n")
    (self.layer / "module.json").write_text(json.dumps({"base": self.base}))
    self.meta = self.dir / "metadata"
    self.meta.write_bytes(zg.encode({"id": "port", "name": "Port", "description": "Test", "author": "Test", "version": "1.0.0"}))
    self.out = self.dir / "port"

  def tearDown(self):
    self.assertEqual((self.repo / ".git/index").read_bytes(), self.index)
    self.assertEqual((self.repo / self.name).read_text(), "original\n")

  def package(self):
    source.pack_port(self.repo, [self.layer], self.out, self.meta, ["DODGE_INTREPID_2003"], True, [], system=True)
    item = json.loads((self.out / "module.json").read_bytes())
    item["files"] = [{"path": n, "size": 8, "sha256": zg.digest(b"changed\n")} for n in (self.name, self.extra)]
    index = {"format": 4, "name": "Test", "modules": [item]}
    src = {"host": "github", "project": "owner/ZeroG", "commit": "a" * 40, "branch": "main"}
    with self.assertRaisesRegex(zg.Invalid, "format 5"):
      zg.read_catalog(src, index, None)
    row = zg.read_catalog(src, dict(index, format=5), None)["packages"][0]
    return dict(row, **src, source="local", consent=row["manifest"], enabled=True, assets={})

  def test_packing_and_system_consent(self):
    with self.assertRaisesRegex(ValueError, "separate build"):
      source.pack_port(self.repo, [self.layer], self.out, self.meta, ["DODGE_INTREPID_2003"], True, [])
    self.assertFalse(self.out.exists())
    item = self.package()
    self.assertTrue(item["port"]["system"])
    self.assertEqual(set(item["requires"]), {self.name, self.extra})
    data = {"port": item["manifest"], "experimental": True}
    with self.assertRaisesRegex(zg.Invalid, "complete system"):
      zg.confirm_release(data, item, True)
    data["system"] = item["manifest"]
    with self.assertRaisesRegex(zg.Invalid, "direct local"):
      zg.confirm_release(data, item, False)
    zg.confirm_release(data, item, True)
    for v in (False, 1, None, "true"):
      with self.assertRaises(ValueError):
        native.validate_port(dict(item, port=dict(item["port"], system=v)))

  def test_export_separates_tests_without_hiding_runtime_changes(self):
    test = "openpilot/common/tests/test_package.py"
    for path in (test, self.name):
      f = self.repo / path
      f.parent.mkdir(parents=True, exist_ok=True)
      f.write_text("changed\n")
    private = dict(os.environ, GIT_INDEX_FILE=str(self.dir / "private.index"))
    source.git(self.repo, "read-tree", self.base, env=private)
    source.git(self.repo, "add", test, self.name, env=private)
    tree = source.git(self.repo, "write-tree", env=private).decode().strip()
    tip = source.git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                     "commit-tree", tree, "-p", self.base, "-m", "Test").decode().strip()
    (self.repo / self.name).write_text("original\n")
    report = source.export(self.repo, self.base, tip, self.out, runtime_only=True)
    self.assertEqual(report["developmentOnly"], [test])
    self.assertEqual((self.out / "files" / self.name).read_text(), "changed\n")
    self.assertFalse((self.out / "files" / test).exists())
    self.assertTrue((self.repo / test).exists())

  def test_system_update_needs_the_same_base_and_api(self):
    item = self.package()
    native.write_state(self.root, {"sources": [], "installed": [item], "active": {}})
    api = {"Port": 1, "ExternalPort": 1}
    def reader(cmd, *args):
      if cmd == "rev-parse":
        return args[-1].split("^")[0]
      if cmd == "ls-tree" and args[-1] in (compat.API, compat.BRAND):
        return "100644 blob 123" if args[-1] == compat.API else ""
      if cmd == "show":
        return json.dumps(api)
      return compat.local_reader(self.repo)(cmd, *args)
    for target, reason in [(self.base, "cannot boot"), ("b" * 40, "needs a build")]:
      with self.assertRaisesRegex(ValueError, "incompatible"):
        compat.check_revision(reader, target, self.root)
      blocked = compat.blocked(self.root, runtime.read_state(self.root))
      self.assertIn(reason, blocked["conflicts"][0]["reason"])
      api["System"] = 1
    compat.check_revision(reader, self.base, self.root)
    self.assertIsNone(compat.blocked(self.root, runtime.read_state(self.root)))

  def test_process_imports_before_activation(self):
    path = "openpilot/system/loggerd/uploader.py"
    process = mock.Mock(module="openpilot.system.loggerd.uploader")
    with mock.patch.object(system, "import_module", side_effect=ImportError("missing helper")) as load:
      system.check_processes([process], ["openpilot/other.py"])
      load.assert_not_called()
      with self.assertRaisesRegex(ImportError, "missing helper"):
        system.check_processes([process], [path])
      with self.assertRaisesRegex(ImportError, "missing helper"):
        system.check_processes([], ["openpilot/selfdrive/controls/plannerd.py"])
    module = mock.Mock(__file__=str(Path.cwd() / path), main=None)
    with mock.patch.object(system, "import_module", return_value=module):
      with self.assertRaisesRegex(ValueError, "entry point"):
        system.check_processes([process], [path])
      module.main = lambda: None
      system.check_processes([process], [path])
      module.__file__ = str(self.repo / path)
      with self.assertRaisesRegex(ValueError, "Wrong system"):
        system.check_processes([process], [path])

  def test_stage_isolation_and_rollback(self):
    item = self.package()
    with mock.patch.object(native, "run_child") as run, mock.patch.object(native.shutil, "disk_usage", return_value=mock.Mock(free=10**10)):
      with self.assertRaisesRegex(ValueError, "Incomplete system build"):
        native.stage(self.root, item, lambda *_: b"changed\n", lambda: True)
      self.assertFalse(list((self.root / "ports").iterdir()))
      self.assertEqual([c.args[0][-5] for c in run.call_args_list], ["-c", "-j2"])
      run.reset_mock()
      with mock.patch.object(system, "build"):
        native.stage(self.root, item, lambda *_: b"changed\n", lambda: True)
      self.assertEqual(run.call_args.args[0][4], "system")
    folder = self.root / "ports" / item["slot"]
    self.assertEqual((folder / self.name).read_text(), "changed\n")
    self.assertFalse((folder / "prebuilt").exists())
    self.assertFalse((folder / ".git").exists())
    native.write_state(self.root, {"sources": [], "installed": [item], "active": {}})
    self.assertEqual(native.activate(self.root), folder)
    self.assertIsNone(native.activate(self.root))
    self.assertFalse(runtime.read_state(self.root)["installed"][0]["enabled"])
    (folder / self.name).write_text("corruption")
    with self.assertRaisesRegex(ValueError, "changed"):
      native.check_slot(self.root, item)

  def test_reserved_files_links_and_running_slot(self):
    for p in ["openpilot/starpilot/galaxy/zerog.py", "openpilot/starpilot/software/zerog_system.py",
              "openpilot/system/updated/updated.py", "openpilot/selfdrive/pandad/panda_safety.cc", "openpilot/system/ui/text.py",
              "panda/board/bootstub.c", "openpilot/cereal/gen/cpp/log.capnp.h", "openpilot/../file.py", "openpilot/lib.so"]:
      self.assertFalse(system.supported(p, True), p)
    for p in (system.MANAGER, "openpilot/starpilot/galaxy/web/js/settings.js", "openpilot/selfdrive/modeld/modeld.py", self.name, self.extra):
      self.assertTrue(system.supported(p, False), p)
    self.assertFalse(system.supported(source.BOARD_MAIN, False))
    folder = self.root / "ports" / ("a" * 64)
    folder.mkdir(parents=True)
    with mock.patch.dict(os.environ, STARPILOT_ZEROG_SLOT=folder.name):
      zg.clean(self.root, runtime.EMPTY)
    self.assertTrue(folder.exists())
    (folder / "link").symlink_to(self.repo)
    with self.assertRaisesRegex(ValueError, "external link"):
      system.digest(folder)

  def test_preserve_boot_confirmation_and_safety_dispatch(self):
    with self.assertRaisesRegex(ValueError, "Rebase manager"):
      system.check_replacement(system.MANAGER, b"missing", b"changed")
    manager = (b'    port = os.environ.get("STARPILOT_ZEROG_SLOT")\n' +
               b"    if port:\n      from openpilot.starpilot.software.zerog_native import confirm\n      confirm(port)\n    # kick AGNOS")
    system.check_replacement(system.MANAGER, manager, manager + b"\n")
    with self.assertRaisesRegex(ValueError, "Keep ZeroG"):
      system.check_replacement(system.MANAGER, manager, manager.replace(b"confirm(port)", b"pass"))
    original = (b"    default:\n      set_intercept_relay(true, false);\n      break;\n" +
                b"  current_board->init();\n  harness_init();\n  // init to SILENT and can silent\n")
    branch = (b"    case SAFETY_FIXTURE:\n      set_intercept_relay(true, false);\n      heartbeat_counter = 0U;\n" +
              b"      heartbeat_lost = false;\n      if (GET_FLAG(param, MODE_A) && GET_FLAG(param, MODE_B)) {\n" +
              b"        current_board->set_can_mode(CAN_MODE_OBD_CAN2);\n      } else {\n" +
              b"        current_board->set_can_mode(CAN_MODE_NORMAL);\n      }\n      can_silent = false;\n      break;\n")
    system.check_board(original, branch + original)
    comment = b"      // First generation only; use the normal bus otherwise.\n"
    guarded = branch.replace(b"      if (", comment + b"      if (").replace(b"&& GET_FLAG", b"&& !GET_FLAG")
    system.check_board(original, guarded + original)
    for edit in (guarded.replace(b"if (GET_FLAG", b"if (!GET_FLAG"), guarded.replace(b"&&", b"||"),
                 guarded.replace(comment, comment[:-1] + b"\\\n"), guarded.replace(comment, b"      // x??/\n"),
                 guarded.replace(b"!GET_FLAG", b"!!GET_FLAG"), guarded.replace(comment, b"      can_silent = false;\n")):
      with self.assertRaises(ValueError):
        system.check_board(original, edit + original)
    with self.assertRaises(ValueError):
      source.check_board_startup(original, branch + original)
    for edit in (branch.replace(b"FIXTURE", b"SILENT"), branch.replace(b"heartbeat_counter = 0U;", b""),
                 branch.replace(b"MODE_A", b"1"), branch.replace(b"heartbeat_lost", b"heartbeat_disabled")):
      with self.assertRaises(ValueError):
        system.check_board(original, edit + original)

  def test_system_ui_without_vehicle(self):
    import io
    import shutil
    from PIL import Image
    shutil.rmtree(self.layer / "files")
    path = "openpilot/starpilot/galaxy/web/assets/icon.png"
    image = io.BytesIO()
    Image.new("RGB", (32, 32)).save(image, "PNG")
    raw = image.getvalue()
    file = self.layer / "files" / path
    file.parent.mkdir(parents=True)
    file.write_bytes(raw)
    source.pack_port(self.repo, [self.layer], self.out, self.meta, [], False, [], system=True)
    self.assertEqual((self.out / "files" / path).read_bytes(), raw)
    entry = json.loads((self.out / "module.json").read_bytes())
    entry["files"] = [{"path": path, "size": len(raw), "sha256": zg.digest(raw)}]
    row = zg.package({"host": "github", "project": "test", "commit": self.base}, entry)
    self.assertEqual(native.validate_port(row)["platforms"], [])
    row.update(consent=row["manifest"], enabled=True, assets={}, host="github", project="test", commit=self.base)
    with mock.patch.object(native, "run_child"), mock.patch.object(system, "build"), \
         mock.patch.object(native.shutil, "disk_usage", return_value=mock.Mock(free=10**10)):
      native.stage(self.root, row, lambda *_: raw, lambda: True)
      self.assertEqual((self.root / "ports" / row["slot"] / path).read_bytes(), raw)
      broken = b"invalid"
      row["files"][0].update(size=len(broken), sha256=zg.digest(broken))
      with self.assertRaisesRegex(ValueError, "Invalid module asset"):
        native.stage(self.root, row, lambda *_: broken, lambda: True)
    for name in (self.name, "opendbc_repo/opendbc/car/values.py", "openpilot/selfdrive/controls/controlsd.py", system.MANAGER):
      with self.assertRaisesRegex(ValueError, "platform"):
        native.validate_port(dict(row, files=[{"path": name}]))
    for fields in ({"dashcam": True}, {"firmware": {"panda_h7": "a" * 64}}):
      with self.assertRaisesRegex(ValueError, "platform"):
        native.validate_port(dict(row, port=dict(row["port"], **fields)))

  def test_system_media_limits(self):
    import io
    import wave
    sound = "openpilot/selfdrive/assets/sounds/chime.wav"
    data = io.BytesIO()
    with wave.open(data, "wb") as file:
      file.setparams((1, 2, 48000, 0, "NONE", ""))
      file.writeframes(b"\x00\x00" * 12)
    source.validate_payload(sound, data.getvalue())
    self.assertTrue(system.supported(sound, False))
    item = self.package()
    with self.assertRaisesRegex(ValueError, "release alert"):
      native.validate_port(dict(item, files=[{"path": sound}], requires={sound: "a" * 40}))
    self.assertFalse(system.supported("openpilot/system/manager/icon.png", True))
    source.validate_payload(source.WEB_MANIFEST, b'{"scope":"./","id":"./","start_url":"./"}')
    for path, raw in ((sound, data.getvalue()[:-3]), (source.WEB_MANIFEST, b'{"start_url":"/"}'),
                      ("openpilot/starpilot/ui/card.jpg", data.getvalue()), ("openpilot/starpilot/ui/card.png", b"x" * (6 * 1024**2 + 1))):
      with self.assertRaises(ValueError):
        source.validate_payload(path, raw)

  def test_module_worker_requires_confirmed_unchanged_slot(self):
    from copy import deepcopy
    import shutil

    item = self.package()
    item["slot"] = "c" * 64
    folder = self.root / "ports" / item["slot"]
    entry = folder / system.MODULE_API
    entry.parent.mkdir(parents=True)
    entry.write_text('def handle(action, data):\n  return {"action": action, "data": data}\n')
    item["files"].append({"path": system.MODULE_API, "sha256": zg.digest(entry.read_bytes()), "size": entry.stat().st_size})
    # Give the child just the worker and its import dependencies.
    for module in (system, source, native, system.registry):
      dest = folder / Path(module.__file__).resolve().relative_to(Path.cwd())
      dest.parent.mkdir(parents=True, exist_ok=True)
      shutil.copyfile(module.__file__, dest)
    for package in ("openpilot", "openpilot/starpilot", "openpilot/starpilot/galaxy", "openpilot/starpilot/software"):
      (folder / package / "__init__.py").touch()
    state = {"sources": [], "installed": [item], "active": {}, "native": {"trial": item["slot"]}}
    native.write_state(self.root, state)
    request = {"id": item["id"], "action": "read", "data": {"count": 7}}
    with mock.patch.dict(os.environ, STARPILOT_ZEROG_SLOT=item["slot"]), \
         mock.patch.object(native, "__file__", str(folder / "openpilot/starpilot/software/zerog_native.py")):
      with self.assertRaisesRegex(ValueError, "not active"):
        native.module_request(request, lambda: True, self.root)
      state["native"] = {"good": deepcopy(item)}
      native.write_state(self.root, state)
      self.assertEqual(native.module_request(request, lambda: True, self.root), {"action": "read", "data": {"count": 7}})
      with self.assertRaisesRegex(ValueError, "not active"):
        native.module_request(dict(request, id="other"), lambda: True, self.root)
      with self.assertRaisesRegex(ValueError, "Park"):
        native.module_request(request, lambda: False, self.root)
      entry.write_text("raise Exception()")
      with self.assertRaisesRegex(ValueError, "changed"):
        native.module_request(request, lambda: True, self.root)
      runtime.request_safe_mode(self.root)
      with self.assertRaisesRegex(ValueError, "not active"):
        native.module_request(request, lambda: True, self.root)

  def test_new_mode_is_append_only_and_needs_its_own_test(self):
    from openpilot.starpilot.software import zerog_registry as registry
    mode = "intrepid"
    header, test = registry.files(mode)
    files = [header, test, registry.SCHEMA]
    old = b"  enum SafetyModel {\n    silent @0;\n    noOutput @19;\n  }\n"
    new = old.replace(b"  }", b"    intrepid @20;\n  }")
    self.assertEqual(registry.number(mode, old, new), 20)
    for broken in (new.replace(b"@20", b"@19"), new.replace(b"@20", b"@21"), new.replace(b"silent", b"renamed"), old):
      with self.assertRaises(ValueError):
        registry.number(mode, old, broken)
    with self.assertRaises(ValueError):
      registry.number(None, old, new)
    for value in ("", "../mode", "1mode", "no_output", "Test"):
      with self.assertRaises(ValueError):
        registry.number(value, old, new)
    pin = {registry.SCHEMA: "1" * 40}
    registry.validate(mode, files, pin)
    for paths, pins in ((files[1:], pin), (files[:1], pin), (files, {}), (files, {**pin, test: "2" * 40}),
                        (files + [registry.TESTS + "test_defaults.py"], pin)):
      with self.assertRaises(ValueError):
        registry.validate(mode, paths, pins)
    rule = {"safetyMode": mode, "system": True, "dashcam": True, "firmware": {"panda_h7": "a" * 64}, "platforms": ["DODGE_INTREPID_2003"]}
    item = {"port": rule, "files": [{"path": p} for p in files], "experimental": True, "requires": pin}
    self.assertEqual(native.validate_port(item), rule)
    for fields in ({"safetyMode": None}, {"system": False}, {"firmware": {}}):
      with self.assertRaises(ValueError):
        native.validate_port(dict(item, port=dict(rule, **fields)))
    with self.assertRaisesRegex(zg.Invalid, "format 6"):
      zg.read_catalog({}, {"modules": [item], "format": 5}, None)
    self.assertFalse(system.supported(registry.SAFETY + "safety.h", True))
    self.assertFalse(system.supported(registry.SAFETY + "declarations.h", True))
