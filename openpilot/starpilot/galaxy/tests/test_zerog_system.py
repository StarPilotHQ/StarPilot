import json
import os
import sys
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
    self.js = "openpilot/starpilot/galaxy/web/js/panel.js"
    self.original = "".join(f"// line {n};\n" for n in range(15)).encode()
    (self.repo / self.js).parent.mkdir(parents=True)
    (self.repo / self.js).write_bytes(self.original)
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
    self.meta.write_bytes(zg.encode({"id": "port", "experimental": True, "name": "Port", "description": "Test", "author": "Test", "version": "1.0.0"}))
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

  def test_vehicle_data_and_limit_edits_in_the_same_file(self):
    from openpilot.starpilot.connect import provider
    path = "opendbc_repo/opendbc/car/values.py"
    original = source.git(self.repo, "rev-parse", self.base + ":" + path).decode().strip()
    src = {"host": "github", "project": "owner/ZeroG", "commit": "a" * 40, "branch": "main"}
    port = {"platforms": ["DODGE_INTREPID_2003"], "dashcam": False, "firmware": {}}

    def stage(data):
      files = [{"path": path, "size": len(data), "sha256": zg.digest(data)}]
      row = zg.package(src, dict(json.loads(self.meta.read_bytes()), base=self.base, files=files, requires={path: original}, port=port))
      item = dict(row, **src, source="local", consent=row["manifest"], enabled=True, assets={})
      with mock.patch.object(native, "run_child"):
        native.stage(self.root, item, lambda *_: data, lambda: True)
      return item

    self.enterContext(mock.patch.object(provider, "root_path", return_value=self.dir))
    cloud = self.enterContext(mock.patch.object(provider, "configuration", return_value={"active": "comma", "selected": "comma"}))
    old = stage(b"NAME = 'Updated'\nACCEL_MIN = -4.0\nACCEL_MAX = 4.0\nMAX_LAT_ACCEL = 4.0\n")
    self.assertFalse(native.policy.required(old))
    for change in (b"MAX_LAT_ACCEL = 4.1", b"ACCEL_MIN = -4.01", b"ACCEL_MAX = 4.01"):
      with self.assertRaisesRegex(ValueError, "Requires Konik"):
        stage(change + b"\n")
    with self.assertRaisesRegex(ValueError, "Requires Konik"):
      stage(b"STEER_MAX = 100\n")
    self.assertTrue((self.root / "ports" / old["slot"]).is_dir())
    cloud.return_value = {"active": "konik", "selected": "konik"}
    changed = stage(b"STEER_MAX = 100\n")
    self.assertEqual(native.policy.required(changed), "konik")
    cloud.return_value = {"active": "comma", "selected": "comma"}
    self.assertFalse(native.provider_ready(changed))
    self.assertTrue(native.provider_ready(old))

  def test_new_controller_helper_and_worker_can_share_a_native_port(self):
    path = "openpilot/selfdrive/controls/lib/sample_helper.py"
    step = "extension/worker_sample.py"
    code = {path: b"VALUE = 1\n", step: b"def step(ctx): pass\n"}
    src = {"host": "github", "project": "owner/ZeroG", "commit": "a" * 40, "branch": "main"}
    port = {"platforms": ["DODGE_INTREPID_2003"], "dashcam": True, "firmware": {},
            "extension": {"version": 1, "access": ["python"], "workers": {"sample": {"mode": "parked"}}}}
    files = [{"path": p, "size": len(raw), "sha256": zg.digest(raw)} for p, raw in code.items()]
    row = zg.package(src, dict(json.loads(self.meta.read_bytes()), experimental=True, base=self.base, files=files, port=port))
    item = dict(row, **src, source="local", consent=row["manifest"], enabled=True, assets={})

    def stage():
      with mock.patch.object(native, "provider_ready", return_value=True), mock.patch.object(native, "run_child"):
        native.stage(self.root, item, lambda url, _: code[url.split("/files/")[1]], lambda: True)

    stage()
    slot = self.root / "ports" / item["slot"]
    self.assertEqual((slot / path).read_bytes(), code[path])
    self.assertTrue((slot / ".zerog-extensions/services").exists())
    self.assertFalse((self.repo / path).exists())
    original = compat.local_reader(self.repo)

    def occupied(command, *args):
      if command == "ls-tree" and args[-1] == path:
        return "100644 blob " + "1" * 40 + "\t" + path
      return original(command, *args)

    with mock.patch.object(compat, "local_reader", return_value=occupied), self.assertRaisesRegex(ValueError, "pin each file"):
      stage()
    self.assertEqual((slot / path).read_bytes(), code[path])

  def test_model_unpack_does_not_invalidate_system_slot(self):
    from openpilot.common.file_chunker import materialize_file_chunked, package_file
    self.enterContext(mock.patch.object(runtime, "ROOT", self.root))
    item = self.package()
    item["assets"] = {}
    with mock.patch.object(system, "build"), mock.patch.object(native, "run_child"), mock.patch.object(
        native.shutil, "disk_usage", return_value=mock.Mock(free=10**10)):
      native.stage(self.root, item, lambda *_: b"changed\n", lambda: True)
    folder = self.root / "ports" / item["slot"]
    source_file = self.dir / "input"
    data = b"split model"
    source_file.write_bytes(data)
    for name in ("driver.pkl", "monitor.pkl"):
      package_file(source_file, folder / name)
    item["slot"] = system.digest(folder)
    slot = folder.rename(folder.parent / item["slot"])
    state = {"sources": [], "installed": [item], "active": {}}
    native.write_state(self.root, state)
    self.assertEqual(native.activate(self.root), slot)
    native.confirm(self.root, slot.name)
    with mock.patch.dict(os.environ, STARPILOT_ZEROG_SLOT=slot.name, STARPILOT_ZEROG_RELEASE=str(self.repo)):
      for name in ("driver.pkl", "monitor.pkl"):
        cached = materialize_file_chunked(slot / name)
        self.assertEqual(cached.read_bytes(), data)
        self.assertEqual(cached.name, name + ".unchunked")
        cached.write_bytes(b"x" * len(data))
        self.assertEqual(materialize_file_chunked(slot / name).read_bytes(), data)
      self.assertEqual(system.digest(slot), slot.name)
      self.assertEqual(native.activate(self.root), slot)
      self.assertTrue(runtime.read_state(self.root)["installed"][0]["enabled"])
      self.assertFalse(cached.is_relative_to(slot))
      zg.clean(self.root, {"sources": [], "installed": []})
      self.assertTrue(cached.exists())
      (slot / "driver.pkl.chunk01of01").write_bytes(b"x" * len(data))
      with self.assertRaisesRegex(ValueError, "model part digest"):
        materialize_file_chunked(slot / "driver.pkl")
      self.assertIsNone(native.activate(self.root))
      self.assertFalse(runtime.read_state(self.root)["installed"][0]["enabled"])
    zg.clean(self.root, {"sources": [], "installed": []})
    self.assertFalse(cached.exists())
    package_file(source_file, self.dir / "stock.pkl")
    self.assertEqual(materialize_file_chunked(self.dir / "stock.pkl"), self.dir / "stock.pkl.unchunked")

  def stack(self):
    self.build = self.enterContext(mock.patch.object(system, "build"))
    self.enterContext(mock.patch.object(native, "run_child"))
    self.enterContext(mock.patch.object(native.shutil, "disk_usage", return_value=mock.Mock(free=10**10)))
    self.inputs = {}
    packages = []
    self.downloads = []
    for key, line in (("first", 1), ("second", 6), ("third", 11), ("overlap", 1)):
      data = self.original.replace(f"line {line};".encode(), f"{key};".encode())
      self.inputs[key] = data
      packages.append({"name": key, "id": key, "author": "Test", "description": "Test", "version": "1.0.0",
                       "base": self.base, "experimental": True, "settings": [{"id": "flag", "type": "toggle", "default": False, "label": "Flag"}],
                       "port": {"system": True, "platforms": [], "dashcam": False, "firmware": {}},
                       "requires": {self.js: source.git(self.repo, "rev-parse", self.base + ":" + self.js).decode().strip()},
                       "files": [{"path": self.js, "sha256": zg.digest(data), "size": len(data)}]})

    def fetch(url, *_):
      if url == "https://api.github.com/repos/local/ZeroG":
        return zg.encode({"has_issues": True})
      if "/branches/" in url:
        return zg.encode({"commit": {"sha": "a" * 40}})
      if url.endswith("zerog.json"):
        return zg.encode({"format": 5, "name": "Tests", "modules": packages})
      key = url.split("/modules/")[1].split("/")[0]
      self.downloads.append(key)
      return self.inputs[key]

    self.owner = "github.com/local/ZeroG@" + "a" * 40 + "#"
    self.page = lambda payload=None: zg.manage(payload, lambda: True, lambda: None, self.root, fetch=fetch, local=True)
    result = self.page({"action": "add", "host": "github", "ref": "local/ZeroG@main", "revision": self.page()["revision"], "trust": self.owner})
    self.catalog = result["sources"][-1]
    self.assertTrue(self.catalog["issuesEnabled"])

  def change(self, action, module, **kwargs):
    item = next(i for i in self.catalog["packages"] if i["id"] == module)
    return self.page(dict(action=action, source=self.catalog["id"], id=module, revision=self.page()["revision"], trust=self.owner + module,
                          system=item["manifest"], port=item["manifest"], experimental=True, **kwargs))

  def test_combined_build_merge_conflict_and_membership(self):
    self.stack()
    self.change("install", "first")
    self.change("install", "second")
    rows = self.change("install", "third")["installed"]
    self.assertEqual(len({i["slot"] for i in rows}), 1)
    slot = self.root / "ports" / rows[0]["slot"]
    for name in ("first", "second", "third"):
      self.assertIn(name + ";", (slot / self.js).read_text())
    before = (self.root / "state.json").read_bytes()
    with self.assertRaisesRegex(zg.Invalid, "Cannot merge .*first.*overlap"):
      self.change("install", "overlap")
    self.assertEqual((self.root / "state.json").read_bytes(), before)
    self.assertEqual(self.build.call_count, 3)
    with self.assertRaisesRegex(ValueError, "do not match"):
      native.check_slot(self.root, native.selection(rows[:2]))
    self.build.side_effect = ValueError("compile failed")
    with self.assertRaisesRegex(zg.Invalid, "compile failed"):
      self.change("disable", "second")
    self.assertEqual((self.root / "state.json").read_bytes(), before)
    self.build.side_effect = None
    reduced = self.change("disable", "second")["installed"]
    self.assertEqual(reduced[0]["slot"], reduced[2]["slot"])
    self.assertNotEqual(reduced[0]["slot"], rows[0]["slot"])
    self.assertNotIn("second;", (self.root / "ports" / reduced[0]["slot"] / self.js).read_text())
    self.assertEqual(self.change("enable", "second")["installed"][0]["slot"], slot.name)
    self.change("uninstall", "third")
    single = self.change("uninstall", "first")["installed"]
    self.assertEqual(len(single), 1)
    self.assertEqual((self.root / "ports" / single[0]["slot"] / self.js).read_bytes(), self.inputs["second"])
    self.assertEqual(self.downloads, ["first", "second", "third", "overlap"])

  def test_recover_complete_combined_build_and_settings(self):
    self.stack()
    self.change("install", "first")
    self.change("install", "second")
    token = runtime.start_attempt(self.root)
    good = native.activate(self.root)
    native.confirm(self.root, good.name)
    runtime.display_ready(self.root, token)
    self.change("setting", "second", key="flag", value=True)
    self.change("install", "third")
    trial = runtime.start_attempt(self.root)
    self.assertNotEqual(native.activate(self.root), good)
    with self.assertRaisesRegex(zg.Invalid, "startup checks"):
      self.change("disable", "first")
    next_token = runtime.start_attempt(self.root)
    self.assertTrue(next_token and next_token != trial)
    self.assertEqual(native.activate(self.root), good)
    runtime.display_ready(self.root, next_token)
    self.assertEqual(native.activate(self.root), good)
    self.assertEqual([i["enabled"] for i in self.page()["installed"]], [True, True, False])
    with mock.patch.dict(os.environ, STARPILOT_ZEROG_SLOT=good.name):
      self.assertEqual(runtime.module_settings("first", root=self.root), {"flag": False})
      self.assertEqual(runtime.module_settings("second", root=self.root), {"flag": True})
    self.change("enable", "third")
    native.activate(self.root)
    (good / self.js).write_bytes(b"corrupt")
    self.assertIsNone(native.activate(self.root))
    self.assertFalse(any(i["enabled"] for i in self.page()["installed"]))

  def test_multiple_handlers_and_settings_are_separate(self):
    self.stack()
    packages = []
    responses = {}
    for row in self.catalog["packages"][:2]:
      key = row["id"]
      data = f'def handle(action, data): return {{"owner": "{key}"}}\n'.encode()
      responses[key] = data
      packages.append(dict(row, source=self.catalog["id"], commit=self.catalog["commit"], host="github", project="local/ZeroG",
                           files=[{"path": system.MODULE_API, "size": len(data), "sha256": zg.digest(data)}],
                           consent=row["manifest"], enabled=True, assets={}))
    native.stage(self.root, packages[0], lambda url, _: responses[url.split("/modules/")[1].split("/")[0]],
                 lambda: True, others=packages[1:])
    slot = native.check_slot(self.root, native.selection(packages))
    for row in packages:
      self.assertEqual((slot / system.handler_path(row["manifest"])).read_bytes(), responses[row["id"]])
    self.assertFalse((slot / system.MODULE_API).exists())
    duplicate = dict(packages[0], source="other", settingValues={"flag": True})
    native.write_state(self.root, {"sources": [], "installed": [packages[0], duplicate], "active": {}})
    with mock.patch.dict(os.environ, STARPILOT_ZEROG_SLOT=slot.name):
      self.assertEqual(runtime.module_settings("first", root=self.root), {})
      self.assertEqual(runtime.module_settings("first", source="other", root=self.root), {"flag": True})
    with self.assertRaisesRegex(ValueError, "same module ID"):
      native.stage(self.root, packages[0], None, lambda: True, others=[duplicate])

  def test_more_than_32_system_modules_and_release_guard(self):
    self.stack()
    parents = []
    for n in range(39):
      key = f"module{n}"
      raw = f"// {key}\n".encode()
      self.inputs[key] = raw
      manifest = zg.digest(raw)
      parents.append(dict(self.catalog["packages"][0], name=key, id=key, source=self.catalog["id"], commit=self.catalog["commit"],
                          host="github", project="local/ZeroG", requires={}, manifest=manifest, consent=manifest, assets={}, enabled=True,
                          files=[{"path": f"openpilot/starpilot/galaxy/web/js/{key}.js", "size": len(raw), "sha256": zg.digest(raw)}]))
    native.stage(self.root, parents[0], lambda url, _: self.inputs[url.split("/modules/")[1].split("/")[0]], lambda: True,
                 others=parents[1:])
    state = runtime.read_state(self.root)
    state["installed"] = parents
    native.write_state(self.root, state)
    result = self.change("install", "first")
    self.assertEqual(len(result["installed"]), 40)
    active = native.activate(self.root)
    native.confirm(self.root, active.name)
    self.assertEqual({i["slot"] for i in self.page()["installed"]}, {active.name})
    reader = compat.local_reader(self.repo)
    api = {"Port": 1, "ExternalPort": 1, "System": 1, "CombinedPorts": 1}

    def target(command, *args):
      if args[-1].endswith(compat.API):
        return "100644 blob " if command == "ls-tree" else json.dumps(api)
      return reader(command, *args)

    compat.check_revision(target, self.base, self.root)
    del api["CombinedPorts"]
    with self.assertRaisesRegex(ValueError, "incompatible with StarPilot"):
      compat.check_revision(target, self.base, self.root)
    conflicts = self.page()["blocked"]["conflicts"]
    self.assertEqual(len(conflicts), 40)
    self.assertTrue(all("combined ZeroG build" in row["reason"] for row in conflicts))

  def test_merge_json_keys_without_overwriting_conflicts(self):
    base = {"panel": {"size": 3, "dark": False}, "obsolete": 1}
    left = {"panel": {"size": 4, "dark": False}}
    right = {"panel": {"size": 3, "dark": True}, "obsolete": 1, "new": None}
    result = native.merge_file(self.repo, self.dir, "options.json", zg.encode(base), zg.encode(left), zg.encode(right), "conflict")
    self.assertEqual(json.loads(result), {"panel": {"size": 4, "dark": True}, "new": None})
    for original, a, b in [({}, {"x": 1}, {"x": True}), ({"x": 1}, {}, {"x": 2}), ({"x": [1, 2]}, {"x": [1]}, {"x": [2]})]:
      with self.assertRaisesRegex(ValueError, "conflict"):
        native.merge_object(original, a, b, "conflict")

  def test_firmware_provider_is_checked_on_verified_source_before_build(self):
    from openpilot.starpilot.connect import provider
    path = "opendbc_repo/opendbc/safety/modes/body.h"
    stock = b"const TorqueSteeringLimits limits = {.max_torque = 300};\nint bus = 1;\n"
    base = self.release(self.original, **{path: stock, "panda/board/obj/release": b"release", "upstream-sync.json": b"{}"})
    source.git(self.repo, "update-ref", "--no-deref", "HEAD", base)
    pin = source.git(self.repo, "rev-parse", base + ":" + path).decode().strip()
    cloud = self.enterContext(mock.patch.object(provider, "configuration", return_value={"active": "comma", "selected": "comma"}))
    self.enterContext(mock.patch.object(provider, "root_path", return_value=self.dir))
    self.enterContext(mock.patch.object(native, "safety_dependencies", return_value=""))
    child = self.enterContext(mock.patch.object(native, "run_child"))

    def compiler(dest, env, allowed, profile):
      obj = dest / "panda/board/obj"
      obj.mkdir()
      (obj / (profile + ".bin.signed")).write_bytes(b"fixture")
      return zg.digest(b"fixture")

    build = self.enterContext(mock.patch.object(native, "build_panda", side_effect=compiler))

    def stage(code, image=None):
      src = {"host": "github", "project": "owner/ZeroG", "commit": "a" * 40, "branch": "main"}
      files = [{"path": path, "size": len(code), "sha256": zg.digest(code)}]
      port = {"platforms": ["BODY"], "dashcam": False, "firmware": {"panda_h7": image or zg.digest(b"fixture")}}
      row = zg.package(src, dict(json.loads(self.meta.read_bytes()), base=base, files=files, requires={path: pin}, port=port))
      item = dict(row, **src, source="local", consent=row["manifest"], enabled=True, assets={})
      native.stage(self.root, item, lambda *_: code, lambda: True, profile="panda_h7")
      return item

    bus_edit = stock.replace(b"bus = 1", b"bus = 2")
    previous = stage(bus_edit)
    self.assertFalse(native.policy.required(previous))
    self.assertTrue(any("safety" in call.args[0] for call in child.call_args_list))
    raised = bus_edit.replace(b"300", b"400")
    with self.assertRaisesRegex(ValueError, "Requires Konik"):
      stage(raised)
    self.assertEqual(build.call_count, 1)
    with self.assertRaisesRegex(ValueError, "differs from the reviewed firmware"):
      stage(bus_edit, "f" * 64)
    cloud.return_value = {"active": "konik", "selected": "konik"}
    changed = stage(raised)
    cloud.return_value = {"active": "comma", "selected": "comma"}
    with self.assertRaisesRegex(ValueError, "Requires Konik"):
      native.check_slot(self.root, changed)
    self.assertEqual((native.check_slot(self.root, previous) / path).read_bytes(), bus_edit)

  def test_firmware_conflicts_stop_before_build(self):
    item = self.package()
    item["port"]["firmware"] = {"panda_h7": "a" * 64}
    other = dict(item, id="second", port=dict(item["port"], firmware={"panda_h7": "b" * 64}))
    with self.assertRaisesRegex(ValueError, "Conflicting Panda builds"):
      native.stage(self.root, item, None, lambda: True, others=[other])
    other["port"] = dict(item["port"], dashcam=False)
    with self.assertRaisesRegex(ValueError, "Conflicting Dashcam Mode"):
      native.stage(self.root, item, None, lambda: True, others=[other])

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
    report = source.export(self.repo, self.base, tip, self.out, experimental=False, runtime_only=True)
    self.assertEqual(report["developmentOnly"], [test])
    self.assertEqual((self.out / "files" / self.name).read_text(), "changed\n")
    self.assertFalse((self.out / "files" / test).exists())
    self.assertTrue((self.repo / test).exists())

  def release(self, data, **files):
    env = dict(os.environ, GIT_INDEX_FILE=str(self.dir / "next-index"))

    def run(*args, raw=None):
      return source.git(self.repo, *args, env=env, data=raw).decode().strip()

    run("read-tree", self.base)
    api = {"Port": 1, "ExternalPort": 1, "System": 1, "CombinedPorts": 1, "SystemRebuild": 1}
    for path, raw in {self.js: data, compat.API: zg.encode(api), **files}.items():
      blob = run("hash-object", "-w", "--stdin", raw=raw)
      run("update-index", "--add", "--cacheinfo", "100644," + blob + "," + path)
    return run("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit-tree", run("write-tree"), "-p", self.base, "-m", "Update")

  def test_system_from_other_branch_and_automatic_combined_update(self):
    self.stack()
    release = self.release(self.original.replace(b"line 13;", b"upstream;"))
    source.git(self.repo, "update-ref", "--no-deref", "HEAD", release)
    self.change("install", "first")
    self.change("install", "second")
    first = native.activate(self.root)
    native.confirm(self.root, first.name)
    self.assertIn(b"upstream;", (first / self.js).read_bytes())
    self.change("setting", "first", key="flag", value=True)
    next_release = self.release(self.original.replace(b"line 10;", b"updated;"))
    reader = compat.local_reader(self.repo)
    compat.check_revision(reader, next_release, self.root)
    with self.assertRaisesRegex(ValueError, "Rebuild"):
      native.verify_update(self.root, self.repo, next_release)
    with self.assertRaisesRegex(ValueError, "Park"):
      native.prepare_update(self.repo, next_release, lambda: False, mock.Mock(), root=self.root)
    native.prepare_update(self.repo, next_release, lambda: True, mock.Mock(), root=self.root)
    native.verify_update(self.root, self.repo, next_release)
    self.assertEqual(native.activate(self.root), first)
    self.assertEqual(reader("rev-parse", "HEAD").strip(), release)
    self.assertEqual(self.build.call_count, 3)
    native.prepare_update(self.repo, next_release, lambda: True, mock.Mock(), root=self.root)
    self.assertEqual(self.build.call_count, 3)
    source.git(self.repo, "update-ref", "--no-deref", "HEAD", next_release)
    slot = native.activate(self.root)
    self.assertNotEqual(slot, first)
    actual = (slot / self.js).read_bytes()
    self.assertIn(b"updated;", actual)
    self.assertNotIn(b"upstream;", actual)
    for value in (b"first;", b"second;"):
      self.assertIn(value, actual)
    native.confirm(self.root, slot.name)
    state = runtime.read_state(self.root)
    self.assertEqual(state["installed"][0]["settingValues"], {"flag": True})
    self.assertTrue(all(i["builtFor"] == next_release and i["base"] == self.base for i in state["installed"]))
    self.assertEqual(self.downloads, ["first", "second"])

  def confirmed_stack(self, *names):
    self.stack()
    for name in names:
      self.change("install", name)
    slot = native.activate(self.root)
    native.confirm(self.root, slot.name)
    return slot

  def prepare(self, target):
    native.prepare_update(self.repo, target, lambda: True, mock.Mock(), root=self.root)

  def test_only_the_conflicting_edit_blocks_a_shared_file(self):
    current = self.confirmed_stack("first", "second")
    self.change("setting", "second", key="flag", value=True)
    target = self.release(self.original.replace(b"line 1;", b"changed;"))
    before = self.page()
    with self.assertRaisesRegex(ValueError, "incompatible"):
      self.prepare(target)
    page = self.page()
    self.assertEqual(page["revision"], before["revision"])
    self.assertEqual(page["history"], before["history"])
    self.assertEqual([i["id"] for i in page["blocked"]["conflicts"]], ["first"])
    self.assertEqual(native.activate(self.root), current)
    reduced = self.page({"action": "disableBlocked", "target": target, "revision": page["revision"]})
    self.assertEqual([i["enabled"] for i in reduced["installed"]], [False, True])
    native.confirm(self.root, native.activate(self.root).name)
    self.prepare(target)
    source.git(self.repo, "update-ref", "--no-deref", "HEAD", target)
    slot = native.activate(self.root)
    native.confirm(self.root, slot.name)
    self.assertEqual((slot / self.js).read_bytes(), self.inputs["second"].replace(b"line 1;", b"changed;"))
    self.assertTrue(self.page()["installed"][1]["settingValues"]["flag"])
    self.assertEqual(self.downloads, ["first", "second"])

  def test_recover_exact_input_from_installed_slot_offline(self):
    current = self.confirmed_stack("first")
    target = self.release(self.original.replace(b"line 13;", b"upstream;"))
    cached = self.root / "inputs" / zg.digest(self.inputs["first"])
    cached.write_bytes(b"x" * len(self.inputs["first"]))
    self.prepare(target)
    native.verify_update(self.root, self.repo, target)
    self.assertEqual(cached.read_bytes(), self.inputs["first"])
    self.assertEqual(native.activate(self.root), current)
    self.assertEqual(self.downloads, ["first"])

  def test_merged_data_cannot_replace_a_missing_original(self):
    current = self.confirmed_stack("first", "second")
    target = self.release(self.original)
    before = self.page()
    cached = self.root / "inputs" / zg.digest(self.inputs["first"])
    cached.unlink()
    with self.assertRaisesRegex(ValueError, "original files"):
      self.prepare(target)
    self.assertIsNone(self.page()["blocked"])
    self.assertFalse(cached.exists())
    self.assertEqual(self.page()["revision"], before["revision"])
    self.assertEqual(native.activate(self.root), current)
    cached.write_bytes(self.inputs["first"])
    self.prepare(target)
    native.verify_update(self.root, self.repo, target)
    self.assertEqual(self.downloads, ["first", "second"])

  def test_storage_and_io_errors_do_not_ask_to_disable_modules(self):
    current = self.confirmed_stack("first", "second")
    target = self.release(self.original)
    before = self.page()
    with mock.patch.object(native.shutil, "disk_usage", return_value=mock.Mock(free=10**9)):
      with self.assertRaisesRegex(ValueError, "6 GB"):
        self.prepare(target)
    self.assertIsNone(self.page()["blocked"])
    self.build.side_effect = OSError("Full")
    with self.assertRaisesRegex(ValueError, "storage"):
      self.prepare(target)
    self.assertIsNone(self.page()["blocked"])
    self.assertEqual(native.activate(self.root), current)
    self.assertEqual(self.page()["revision"], before["revision"])
    self.build.side_effect = None
    self.prepare(target)
    native.verify_update(self.root, self.repo, target)

  def test_repair_corrupt_prepared_copy_only(self):
    current = self.confirmed_stack("first", "second")
    target = self.release(self.original)
    self.prepare(target)
    pending = runtime.read_state(self.root)["native"]["prepared"]
    staged = self.root / "ports" / pending["slot"]
    self.assertNotEqual(current, staged)
    expected = (staged / self.js).read_bytes()
    (staged / self.js).write_bytes(b"damaged")
    with self.assertRaisesRegex(ValueError, "changed"):
      native.verify_update(self.root, self.repo, target)
    with mock.patch.dict(os.environ, STARPILOT_ZEROG_SLOT=staged.name), self.assertRaisesRegex(ValueError, "changed"):
      self.prepare(target)
    self.assertEqual((staged / self.js).read_bytes(), b"damaged")
    self.assertIsNone(self.page()["blocked"])
    self.prepare(target)
    self.assertEqual((staged / self.js).read_bytes(), expected)
    self.assertEqual(native.activate(self.root), current)
    native.verify_update(self.root, self.repo, target)
    self.assertEqual(self.downloads, ["first", "second"])

  def test_cleanup_does_not_delete_an_update_being_prepared(self):
    current = self.confirmed_stack("first")
    pending = self.root / "ports" / ("c" * 64)
    pending.mkdir()
    with compat.exclusive(ValueError), self.assertRaisesRegex(zg.Invalid, "updating"):
      self.change("setting", "first", key="flag", value=True)
    self.assertTrue(pending.exists())
    self.assertFalse(self.page()["installed"][0]["settingValues"]["flag"])
    self.change("setting", "first", key="flag", value=True)
    self.assertFalse(pending.exists())
    self.assertEqual(native.activate(self.root), current)

  def test_missing_hook_leaves_other_modules_and_reports_dependents(self):
    from openpilot.starpilot.galaxy.tests.test_zerog_hooks import CODE, PANEL, package
    self.stack()
    api = dict.fromkeys(("Port", "ExternalPort", "CombinedPorts", "SystemRebuild", "Hooks", "Relationships"), 1)
    initial = self.release(self.original, **{"openpilot/panel.py": PANEL, compat.API: zg.encode(api)})
    source.git(self.repo, "update-ref", "--no-deref", "HEAD", initial)
    (self.repo / "openpilot/panel.py").write_bytes(PANEL)
    items = []
    for key in ("removed", "other", "dependent"):
      data = package(key)
      if key != "removed":
        data["port"]["targets"] = {"openpilot.panel:draw": "decorate"}
      if key == "dependent":
        data["depends"] = {"removed": "1.0.0"}
      row = zg.package(self.catalog, data)
      items.append(dict(row, source=self.catalog["id"], commit=self.catalog["commit"], host="github", project="local/ZeroG",
                        consent=row["manifest"], assets={}, enabled=True))
    native.stage(self.root, items[0], lambda *_: CODE, lambda: True, others=items[1:])
    state = runtime.read_state(self.root)
    state["installed"] = items
    native.write_state(self.root, state)
    current = native.activate(self.root)
    native.confirm(self.root, current.name)
    target = self.release(self.original, **{"openpilot/panel.py": b"def draw(x): return x", compat.API: zg.encode(api)})
    with self.assertRaisesRegex(ValueError, "incompatible"):
      self.prepare(target)
    conflicts = self.page()["blocked"]["conflicts"]
    self.assertEqual([row["id"] for row in conflicts], ["removed", "dependent"])
    self.assertIn("Requires removed", conflicts[1]["reason"])
    self.assertEqual(native.activate(self.root), current)

  def test_bad_rebase_or_compile_preserves_current_install(self):
    self.stack()
    self.change("install", "first")
    current = native.activate(self.root)
    native.confirm(self.root, current.name)
    before = (self.root / "state.json").read_bytes()
    overlap = self.release(self.original.replace(b"line 1;", b"different;"))
    with self.assertRaisesRegex(ValueError, "incompatible"):
      native.prepare_update(self.repo, overlap, lambda: True, mock.Mock(), root=self.root)
    report = compat.blocked(self.root, runtime.read_state(self.root))
    self.assertEqual(report["conflicts"][0]["paths"], [self.js])
    self.build.side_effect = ValueError("failed compile")
    with self.assertRaisesRegex(ValueError, "incompatible"):
      native.prepare_update(self.repo, self.release(self.original), lambda: True, mock.Mock(), root=self.root)
    self.assertEqual(before, (self.root / "state.json").read_bytes())
    self.assertEqual(native.activate(self.root), current)

  def test_failed_trial_on_new_release_cannot_start_old_release(self):
    self.stack()
    self.change("install", "first")
    current = native.activate(self.root)
    native.confirm(self.root, current.name)
    target = self.release(self.original)
    native.prepare_update(self.repo, target, lambda: True, mock.Mock(), root=self.root)
    source.git(self.repo, "update-ref", "--no-deref", "HEAD", target)
    self.assertTrue(runtime.start_attempt(self.root))
    trial = native.activate(self.root)
    self.assertTrue(trial and trial != current)
    self.assertTrue(runtime.start_attempt(self.root))
    self.assertIsNone(native.activate(self.root))
    self.assertFalse(runtime.read_state(self.root)["installed"][0]["enabled"])

  def test_radar_does_not_need_a_base_or_system_compile(self):
    from openpilot.starpilot.galaxy.tests.test_zerog_radar import DECODER, package
    from openpilot.starpilot.software import zerog_radar
    self.stack()
    src = {"host": "github", "project": "local/ZeroG", "commit": "a" * 40, "branch": "main"}
    item = zg.package(src, package())
    item.update(src, enabled=True, source="local", consent=item["manifest"], assets={})
    native.stage(self.root, item, lambda *_: DECODER, lambda: True)
    self.build.assert_not_called()
    path = native.check_slot(self.root, item)
    self.assertEqual((path / zerog_radar.location(item["manifest"]) / "radar.py").read_bytes(), DECODER)
    self.assertFalse((path / "panda").exists())
    duplicate = dict(item, id="second", manifest="0" * 64, consent="0" * 64)
    with self.assertRaisesRegex(ValueError, "one radar decoder"):
      native.stage(self.root, item, None, lambda: True, others=[duplicate])
    native.write_state(self.root, {"active": {}, "installed": [item], "sources": []})
    with self.assertRaisesRegex(ValueError, "incompatible"):
      compat.check_revision(compat.local_reader(self.repo), self.release(self.original), self.root)
    self.assertIn("radar plugin API", compat.blocked(self.root, runtime.read_state(self.root))["conflicts"][0]["reason"])

  def test_older_release_without_automatic_rebuild_still_blocks(self):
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

  def test_catalog_checks_plain_galaxy_actions_without_importing_module_code(self):
    for path in (system.MODULE_API, system.handler_path("b" * 64)):
      for args in ("action, data", "a, /, b, extra=None", "*args", "a, b, *, extra=None"):
        source.validate_payload(path, f"raise RuntimeError()\ndef handle({args}): pass".encode())
      for args in ("data", "a, b, c", "a, *, b", "a, b, *, c"):
        with self.assertRaisesRegex(ValueError, "handle"):
          source.validate_payload(path, f"def handle({args}): pass".encode())
      with self.assertRaisesRegex(ValueError, "handle"):
        source.validate_payload(path, b"async def handle(action, data): pass")
      # Decorators and aliases can change the call signature. Check those after import.
      source.validate_payload(path, b"@adapter\ndef handle(data): pass")
      source.validate_payload(path, b"def handle(data): pass\nhandle = adapter(handle)")
    source.validate_payload("openpilot/other.py", b"def handle(data): pass")

  def test_galaxy_handler_must_accept_the_actual_call_without_running_it(self):
    def handle(action, data, extra=None):
      self.fail("Preflight ran the handler")

    async def asynchronous(action, data):
      return {}

    for path in (system.MODULE_API, system.handler_path("a" * 64)):
      module = mock.Mock(__file__=str(Path.cwd() / path), handle=handle)
      with mock.patch.object(system, "import_module", return_value=module):
        system.check_processes([], [path])
        for invalid in (None, lambda data: {}, lambda action, *, data: {}, lambda a, b, c: {}, asynchronous):
          module.handle = invalid
          with self.subTest(path=path, handler=invalid), self.assertRaisesRegex(ValueError, "handle"):
            system.check_processes([], [path])

  def test_child_diagnostics_require_a_known_entry_and_data_error(self):
    entry = system.handler_path("a" * 64)
    owner = {"id": "one"}
    errors = {entry: compat.PackageConflict([owner], "Invalid handler", system.MODULE_API)}

    def run(line, code):
      args = [sys.executable, "-c", f"print({line!r}); raise SystemExit({code})"]
      native.run_child(args, self.dir, {}, lambda: True, 5, diagnostics=errors)

    with self.assertRaises(compat.PackageConflict) as result:
      run(entry, os.EX_DATAERR)
    self.assertEqual(result.exception.items, [owner])
    self.assertEqual(result.exception.path, system.MODULE_API)
    for line, code in ((entry, 1), ("unknown", os.EX_DATAERR)):
      with self.assertRaisesRegex(ValueError, "Port checks"):
        run(line, code)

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

  def test_vendored_extension_must_resolve_inside_the_slot(self):
    from openpilot.common import vendor_manifest
    path = "device_repo/device/client.py"
    with mock.patch.object(vendor_manifest, "EXTENSIONS", {"device_repo"}):
      self.assertTrue(system.supported(path, False))
      self.assertTrue(system.device_library(path))
      self.assertTrue(system.supported("device_repo/device/protocol/frame.py", False))
      self.assertEqual(system.vendor_module("device_repo/device/__init__.py"), "device")
      for bad in ("device_repo/other/client.py", "device_repo/device/../main.py", "device_repo/device/tests/fixture.py",
                  "device_repo/device/driver.so", "device_repo/device/install.sh", "other_repo/other/client.py"):
        self.assertFalse(system.supported(bad, False), bad)
      with mock.patch("importlib.util.find_spec") as spec:
        spec.return_value.origin = str(Path.cwd() / path)
        system.check_processes([], [path])
        spec.assert_called_once_with("device.client")
        spec.side_effect = ModuleNotFoundError("device")
        with self.assertRaisesRegex(ValueError, "Wrong system package import"):
          system.check_processes([], [path])
        spec.side_effect = None
        spec.return_value.origin = str(self.dir / path)
        with self.assertRaisesRegex(ValueError, "Wrong system package import"):
          system.check_processes([], [path])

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
    item["platforms"] = item["port"]["platforms"]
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
      other = deepcopy(item)
      other.update(id="next", manifest="f" * 64, consent="f" * 64)
      handler = folder / system.handler_path(other["manifest"])
      handler.write_text('def handle(action, data): return {"owner": "next"}\n')
      other["files"][-1].update(size=handler.stat().st_size, sha256=zg.digest(handler.read_bytes()))
      first = folder / system.handler_path(item["manifest"])
      first.write_bytes(entry.read_bytes())
      state["installed"].append(other)
      state["native"]["good"] = native.selection(state["installed"])
      native.write_state(self.root, state)
      self.assertEqual(native.module_request(dict(request, id="next"), lambda: True, self.root), {"owner": "next"})
      self.assertEqual(native.module_request(request, lambda: True, self.root)["data"], {"count": 7})
      state["installed"].pop()
      state["native"]["good"] = deepcopy(item)
      native.write_state(self.root, state)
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
    self.assertIsNone(native.policy.required(item))
    for fields in ({"safetyMode": None}, {"system": False}, {"firmware": {}}):
      with self.assertRaises(ValueError):
        native.validate_port(dict(item, port=dict(rule, **fields)))
    with self.assertRaisesRegex(zg.Invalid, "format 6"):
      zg.read_catalog({}, {"modules": [item], "format": 5}, None)
    self.assertFalse(system.supported(registry.SAFETY + "safety.h", True))
    self.assertFalse(system.supported(registry.SAFETY + "declarations.h", True))
