from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from urllib.error import HTTPError
import wave

from openpilot.starpilot import zerog as runtime
from openpilot.starpilot.galaxy import zerog as zg


class TestZeroG(TestCase):
  def setUp(self):
    tmp = TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    self.parked = True
    self.data = {}
    self.update("1.0.0")
    self.state = self.run_action()
    self.run_action("add", host="github", ref="example/branch")
    self.source = self.state["sources"][-1]["id"]

  def update(self, version):
    files = {name: [{"path": path, "size": len(data), "sha256": zg.digest(data)}] for name, path, data in (
      ("vehicle", "vehicle.json", zg.encode({"make": "Dodge", "model": "Intrepid", "year": 2003, "mode": "dashcam"})),
      ("test", "theme.json", zg.encode({"palette": {"text": "#FFFF00FF", "cardFill": "#974FD3FF", "cardBorder": "#101010FF"}})),
      ("source", "opendbc_repo/opendbc/safety/modes/honda.h", b"example"),
    )}
    self.data["vehicle.json"] = zg.encode({"make": "Dodge", "model": "Intrepid", "year": 2003, "mode": "dashcam"})
    self.data["theme.json"] = zg.encode({"palette": {"text": "#FFFF00FF", "cardFill": "#974FD3FF", "cardBorder": "#101010FF"}})
    self.data["branch"] = zg.encode({"commit": {"sha": "1" * 40}})
    modules = [{"id": k, "author": "Example", "name": k, "description": "Example", "version": version, "experimental": False, "files": f,
                    "base": "2" * 40 if k == "source" else ""} for k, f in files.items()]
    self.data["zerog.json"] = zg.encode({"format": 1, "name": "Test", "modules": modules})

  def run_action(self, action="", **kwargs):
    def get(url, *_):
      if url == "https://api.github.com/repos/example/branch":
        raise zg.NotFound("No such repo")
      return self.data[url.split("/")[-1]]
    if action in ("install", "enable", "add", "track"):
      kwargs.setdefault("trust", "github.com/example/ZeroG@" + "1" * 40 + "#" + kwargs.get("id", ""))
    p = dict(action=action, revision=kwargs.pop("revision", self.state["revision"]), **kwargs) if action else None
    self.state = zg.manage(p, lambda: self.parked, lambda: None, self.root, get)
    return self.state

  def test_revision_only_never_writes_or_fetches(self):
    path = self.root / "state.json"
    original = path.read_bytes()
    revision = zg.manage(None, lambda: True, lambda: None, self.root, self.fail, local=True, revision_only=True)
    self.assertEqual(revision, {"revision": self.state["revision"]})
    self.assertEqual(path.read_bytes(), original)
    self.assertFalse(zg.LOCK.locked())

  def test_driving_models_require_review_regardless_of_experimental_label(self):
    repository = "https://huggingface.co/example/models/resolve/main"
    raw = self.data["models.json"] = zg.encode({"repository": repository})
    index = zg.decode(self.data["zerog.json"])
    module = {"id": "models", "author": "Example", "name": "Models", "description": "Example", "version": "1.0.0", "experimental": True,
              "files": [{"path": "models.json", "size": len(raw), "sha256": zg.digest(raw)}]}
    unmarked = zg.package(self.state["sources"][-1], dict(module, experimental=False))
    self.assertFalse(unmarked["experimental"])
    with self.assertRaisesRegex(zg.Invalid, "startup risk"):
      zg.confirm_release({}, unmarked, True)
    zg.confirm_release({"risk": True}, unmarked, True)
    self.data["zerog.json"] = zg.encode({**index, "modules": [*index["modules"], module]})
    self.run_action("refresh", source=self.source)
    self.run_action("install", source=self.source, id="models", experimental=True)
    self.assertEqual(self.state["installed"][0]["kind"], "Models")
    self.assertEqual(runtime.active(self.root)["models"], [{"repository": repository, "package": "Models"}])
    self.run_action("disable", source=self.source, id="models")
    self.assertNotIn("models", runtime.active(self.root))
    for bad in ("http://huggingface.co/a/b", "https://example.com/a/b", "https://huggingface.co/a/../b", "https://huggingface.co/a/b?x=1", 1):
      with self.assertRaises(zg.Invalid):
        zg.validate_asset("models.json", zg.encode({"repository": bad}), self.root, lambda: True)

  def test_categories_do_not_change_approvals_or_vehicle_compatibility(self):
    source = self.state["sources"][-1]
    theme = zg.lookup(source["packages"], "test")
    self.assertEqual(theme["categories"], ["Themes"])
    self.assertEqual(zg.lookup(source["packages"], "vehicle")["categories"], ["Vehicle Specific"])
    self.run_action("install", source=self.source, id="test")
    index = zg.decode(self.data["zerog.json"])
    index["categories"] = {"test": ["Vehicle Specific", "Widgets"], "vehicle": ["Navigation"]}
    self.data["zerog.json"] = zg.encode(index)
    self.run_action("refresh", source=self.source)
    for item in (zg.lookup(self.state["sources"][-1]["packages"], "test"), self.state["installed"][0]):
      self.assertEqual(set(item["categories"]), {"Vehicle Specific", "Widgets"})
      self.assertEqual(item["manifest"], theme["manifest"])
      self.assertEqual(item["vehicles"], [])
    self.assertTrue(self.state["installed"][0]["enabled"])
    selected = zg.featured.selected_index(index, {"test"})
    self.assertEqual(selected["categories"], {"test": index["categories"]["test"]})
    self.assertEqual(zg.parse_catalog(source.copy(), selected)["packages"][0]["manifest"], theme["manifest"])

  def test_unrecognized_categories_do_not_hide_a_release(self):
    index = zg.decode(self.data["zerog.json"])
    source = self.state["sources"][-1]
    for values in (True, "Themes", [], ["Driving"] * 4, ["<script>"], [{"test": True}]):
      index["categories"] = {"test": values}
      pkg = zg.lookup(zg.parse_catalog(source.copy(), index)["packages"], "test")
      self.assertEqual(zg.plan.categories(pkg), ["Themes"])
    index["categories"] = {"test": ["New group", "Widgets", "Widgets"]}
    pkg = zg.lookup(zg.parse_catalog(source.copy(), index)["packages"], "test")
    self.assertEqual(pkg["categories"], ["Widgets"])

  def test_infer_categories_for_existing_packages(self):
    self.assertEqual(zg.plan.categories({"kind": "Bundle"}), ["Themes", "Sounds"])
    self.assertEqual(zg.plan.categories({"kind": "Theme", "vehicles": ["CAR"]}), ["Vehicle Specific", "Themes"])
    self.assertEqual(zg.plan.categories({"kind": "Port", "port": {"platforms": ["CAR"], "radar": 2}}), ["Vehicle Specific", "Hardware"])
    speed = {"bindings": {"navigation.speed": "limit"}}
    self.assertEqual(zg.plan.categories({"kind": "Port", "port": {"extension": speed}}), ["Driving", "Navigation"])
    ext = {"bindings": {"lateral.controller": "update", "navigation.turn": "turn"}, "access": ["network"]}
    self.assertEqual(zg.plan.categories({"kind": "Port", "port": {"extension": ext}}), ["Driving", "Navigation", "Connectivity"])
    self.assertEqual(zg.plan.categories({"kind": "Port", "port": {"extension": {"service": {}}}}), ["Utilities"])

  def test_author_tested_releases_are_optional_and_pinned_per_package_version(self):
    from openpilot.starpilot.ui.brand import DISPLAY_VERSION
    self.assertEqual(self.state["starpilotVersion"], DISPLAY_VERSION)
    index = zg.decode(self.data["zerog.json"])
    source = self.state["sources"][-1]
    self.assertNotIn("testedOn", zg.lookup(source["packages"], "test"))
    package = zg.lookup(index["modules"], "test")
    for bad in ("7.1.5", None, ["7.1"], [True], ["7.1.5", "7.1.5"], ["7.1.5+"], ["<script>"], [f"7.1.{n}" for n in range(33)]):
      with self.assertRaisesRegex(zg.Invalid, "testedOn"):
        zg.package(source, dict(package, testedOn=bad))
    package["testedOn"] = ["6.7.9", "6.8.0"]
    self.data["zerog.json"] = zg.encode(index)
    self.run_action("refresh", source=self.source)
    self.run_action("install", source=self.source, id="test")
    self.assertEqual(self.state["installed"][0]["testedOn"], ["6.7.9", "6.8.0"])
    package.update(version="1.1.0", testedOn=[DISPLAY_VERSION])
    self.data["zerog.json"] = zg.encode(index)
    self.run_action("refresh", source=self.source)
    self.assertEqual(self.state["installed"][0]["testedOn"], ["6.7.9", "6.8.0"])
    self.run_action("install", source=self.source, id="test")
    self.assertEqual(self.state["installed"][0]["testedOn"], [DISPLAY_VERSION])

  def test_pinned_update_and_recovery(self):
    from openpilot.starpilot.ui.onroad_customization import default_document
    original = default_document()
    self.run_action("install", source=self.source, id="test")
    self.assertEqual(runtime.themed(original, self.root)["palette"]["text"], "#FFFF00FF")
    self.update("2.0.0")
    self.run_action("refresh", source=self.source)
    self.assertEqual(self.state["installed"][0]["version"], "1.0.0")
    self.run_action("install", source=self.source, id="test")
    self.assertEqual(self.state["installed"][0]["version"], "2.0.0")
    self.run_action("reset")
    self.assertEqual(runtime.themed(original, self.root), original)
    self.run_action("uninstall", source=self.source, id="test")
    self.run_action("remove", source=self.source)
    self.run_action("remove", source=self.state["sources"][0]["id"])
    self.assertFalse(self.run_action()["sources"])

  def test_failed_save_keeps_all_restore_points(self):
    item = {"source": self.source, "id": "test"}
    self.run_action("install", **item)
    for action in ["disable", "enable"] * 2:
      self.run_action(action, **item)
    path = self.root / "state.json"
    original = path.read_bytes()
    points = list(zg.history.entries(self.root))
    self.assertEqual(len(points), zg.history.LIMIT)
    replace = zg.os.replace

    def full(src, dest):
      if dest == path:
        raise OSError("Full")
      replace(src, dest)

    with mock.patch.object(zg.os, "replace", full), self.assertRaisesRegex(OSError, "Full"):
      self.run_action("disable", **item)
    self.assertEqual(path.read_bytes(), original)
    self.assertEqual(list(zg.history.entries(self.root)), points)
    self.run_action("disable", **item)
    self.assertFalse(self.state["installed"][0]["enabled"])
    self.assertEqual(list(zg.history.entries(self.root))[1:], points[:-1])

  def test_parked_state_lost_before_save_and_clock_correction(self):
    item = {"source": self.source, "id": "test"}
    with mock.patch.object(zg.history.time, "time_ns", return_value=12345678):
      self.run_action("install", **item)
    first, = list(zg.history.entries(self.root))
    replace = zg.os.replace

    def revoke(src, dest):
      replace(src, dest)
      if dest.parent.name == "history":
        self.parked = False

    with mock.patch.object(zg.os, "replace", revoke), self.assertRaisesRegex(zg.Invalid, "Park"):
      self.run_action("disable", **item)
    self.assertTrue(self.run_action()["installed"][0]["enabled"])
    self.assertEqual(list(zg.history.entries(self.root)), [first])
    self.parked = True
    with mock.patch.object(zg.history.time, "time_ns", return_value=12345677):
      self.run_action("disable", **item)
    newest, old = list(zg.history.entries(self.root))
    self.assertEqual(old, first)
    self.assertTrue(newest[1][0]["enabled"])

  def test_cleanup_error_after_commit_does_not_report_a_failed_install(self):
    with mock.patch.object(zg.history, "prune", side_effect=OSError("Read only")):
      result = self.run_action("install", source=self.source, id="test")
    self.assertEqual(result["revision"], self.run_action()["revision"])
    self.assertTrue(self.state["installed"][0]["enabled"])
    self.assertIn("restore points", result["message"])

  def test_dashcam_registration_and_stale_selection(self):
    from openpilot.starpilot import vehicle_selection as vs
    from opendbc.car.mock.interface import CarInterface
    from opendbc.car import gen_empty_fingerprint
    self.run_action("install", source=self.source, id="vehicle")
    with mock.patch.object(runtime, "active", side_effect=lambda: runtime.read_state(self.root)["active"]):
      choice = vs.dashcam_choice()
      assert choice
      self.assertIn(choice, vs.choices())
      saved = vs.encode(choice.platform)
      with mock.patch.object(vs, "read_saved", return_value=(saved, True)):
        self.assertEqual(vs.startup_candidate(None), "MOCK")
        self.assertEqual(vs.startup_candidate(None, developer_fingerprint=True), "MOCK")
        cp = CarInterface.get_params(vs.startup_candidate(None), gen_empty_fingerprint(), [], True, False, False)
        self.assertTrue(cp.dashcamOnly)
        self.run_action("uninstall", source=self.source, id="vehicle")
        self.assertNotIn(choice, vs.choices())
        self.assertEqual(vs.startup_candidate(None), "MOCK")

  def test_reject_mutation_when_revoked_corrupt_conflicting_or_executable(self):
    self.parked = False
    with self.assertRaises(zg.Invalid):
      self.run_action("install", source=self.source, id="test")
    self.parked = True
    with self.assertRaises(zg.Invalid):
      self.run_action("install", source=self.source, id="source")
    self.data["theme.json"] += b" "
    with self.assertRaises(zg.Invalid):
      self.run_action("install", source=self.source, id="test")
    self.assertEqual(runtime.active(self.root), {})
    with self.assertRaises(zg.Invalid):
      zg.resolve([{"enabled": True, "assets": {"theme.json": {}}}] * 2)
    with self.assertRaises(zg.Invalid):
      zg.manage({"action": "reset", "revision": "old"}, lambda: True, lambda: None, self.root)
    with self.assertRaises(zg.Invalid):
      zg.validate_asset("vehicle.json", self.data["vehicle.json"].replace(b"dashcam", b"active"), self.root, lambda: True)

  def test_missing_catalog_does_not_strand_installed_packages(self):
    self.run_action("install", source=self.source, id="test")
    cached = next(s for s in runtime.read_state(self.root)["sources"] if not s.startswith("default"))
    path = self.root / (cached + ".json")
    path.write_bytes(b"{}")
    self.assertIn("damaged", self.run_action()["message"])
    self.assertTrue(self.state["installed"][0]["enabled"])
    path.unlink()
    runtime.request_safe_mode(self.root)
    self.assertTrue(self.run_action()["safeMode"])
    self.run_action("leaveSafeMode")
    self.assertFalse(self.state["installed"][0]["enabled"])
    self.run_action("uninstall", source=self.source, id="test")
    self.assertFalse(self.state["installed"])

  def test_damaged_state_recovery_requires_safe_mode_local_owner_and_fresh_confirmation(self):
    def manage(payload=None, local=True):
      return zg.manage(payload, lambda: self.parked, lambda: None, self.root, local=local)

    (self.root / "starting").write_text("a" * 32)
    path = self.root / "state.json"
    path.write_bytes(b'{"sources":[')
    page = manage()
    self.assertTrue(page["damaged"])
    repair = {"action": "repair", "revision": page["revision"]}
    with self.assertRaises(zg.Invalid):
      manage(repair)
    self.assertEqual(runtime.start_attempt(self.root), "")
    self.assertTrue(runtime.safe_mode(self.root))
    with self.assertRaises(zg.Invalid):
      manage(repair, local=False)
    self.parked = False
    with self.assertRaises(zg.Invalid):
      manage(repair)
    self.parked = True
    damaged = b'{"sources":[],"installed":null,"active":{}}'
    path.write_bytes(damaged)
    with self.assertRaises(zg.Invalid):
      manage(repair)
    self.assertEqual(path.read_bytes(), damaged)
    repair["revision"] = manage()["revision"]
    page = manage(repair)
    self.assertTrue(page["safeMode"])
    self.assertFalse(page["installed"])
    self.assertEqual((self.root / ("damaged-" + repair["revision"] + ".json")).read_bytes(), damaged)
    with self.assertRaises(zg.Invalid):
      manage(repair)
    page = manage({"action": "leaveSafeMode", "revision": page["revision"]})
    self.assertFalse(page["safeMode"])
    self.assertTrue(page["sources"])
    self.assertFalse(runtime.active(self.root))
    self.assertEqual(runtime.start_attempt(self.root), "")
    self.assertFalse(runtime.safe_mode(self.root))

  def test_repo_shorthand_and_url_share_one_source(self):
    project = "example/custom-repo"
    self.data["custom-repo"] = zg.encode({"default_branch": "release", "has_issues": True})
    self.data["release"] = zg.encode({"commit": {"sha": "2" * 40}})
    for ref in (project, "https://github.com/" + project, project + "@release"):
      self.run_action("add", host="github", ref=ref, trust=f"github.com/{project}@" + "2" * 40 + "#")
      rows = [s for s in self.state["sources"] if s["project"] == project]
      self.assertEqual(len(rows), 1)
      self.assertEqual(rows[0]["branch"], "release")
      self.assertTrue(rows[0]["issuesEnabled"])
      self.assertEqual(rows[0]["id"], zg.trust.key("github", project, "release"))
    self.assertEqual(self.state["installed"], [])

  def test_only_a_missing_public_repo_falls_back_to_a_legacy_branch(self):
    api = "https://api.github.com/repos/me/beta"
    def missing_repo(url, limit):
      self.assertEqual(url, api)
      return zg.download(url, limit, lambda: True, 0)
    with mock.patch.object(zg, "build_opener") as opener:
      opener.return_value.open.side_effect = HTTPError(api, 404, "", {}, None)
      self.assertEqual(zg.public_ref("github", "me/beta", missing_repo), ("github", "me/ZeroG", "beta"))
    get = mock.Mock(side_effect=zg.Invalid("rate limited"))
    for ref in ("https://github.com/me/beta", "me/beta@main", "me/ZeroG@beta"):
      self.assertEqual(zg.public_ref("github", ref, get), zg.source_ref("github", ref))
    get.assert_not_called()
    with self.assertRaisesRegex(zg.Invalid, "rate limited"):
      zg.public_ref("github", "me/beta", get)

  def test_hosts_and_path_validation(self):
    self.assertEqual(zg.source_ref("github", "me"), ("github", "me/ZeroG", ""))
    for host in ("github", "gitlab"):
      self.assertEqual(zg.source_ref(host, " me/custom-repo "), (host, "me/custom-repo", ""))
    self.assertEqual(zg.source_ref("github", "me/custom@beta"), ("github", "me/custom", "beta"))
    self.assertEqual(zg.source_ref("github", "https://gitlab.com/a/b/repo/-/tree/name"), ("gitlab", "a/b/repo", "name"))
    for ref in ("https://localhost/evil", "a/..", "https://github.com@other.org/a/b", "a/b@../c", "a//b"):
      with self.assertRaises(zg.Invalid):
        zg.source_ref("github", ref)
    with self.assertRaises(zg.Invalid):
      zg.decode(b'{"a":1,"a":2}')

  def test_engage_only(self):
    from openpilot.starpilot.audio.sound_pack import SoundPackLoader
    for path, sample in (("engage.wav", 10), ("warning.wav", 20), ("custom.wav", 30)):
      with wave.open(str(self.root / path), "wb") as w:
        w.setparams((1, 2, 48000, 0, "NONE", ""))
        w.writeframes(sample.to_bytes(2, "little") * 64)
    loader = SoundPackLoader(mock.Mock(), self.root)
    with mock.patch("openpilot.starpilot.audio.sound_pack.read_selection", return_value=(b"stock", "stock", True)):
      baseline = loader.refresh(("engage.wav", "warning.wav"), 0)
      with mock.patch.object(runtime, "asset", return_value=self.root / "custom.wav"):
        changed = loader.refresh(("engage.wav", "warning.wav"), 2)
        self.assertIs(baseline["warning.wav"], changed["warning.wav"])
        self.assertNotEqual(baseline["engage.wav"][0], changed["engage.wav"][0])

  def test_owner_required_and_revision_bound(self):
    for trust in (None, "github.com/ExampleAuthor", "gitlab.com/example/ZeroG@" + "1" * 40 + "#test",
                  "github.com/example/ZeroG@" + "2" * 40 + "#test"):
      with self.assertRaisesRegex(zg.Invalid, "trust"):
        self.run_action("install", source=self.source, id="test", trust=trust)
    self.run_action("install", source=self.source, id="test")
    self.run_action("disable", source=self.source, id="test")
    with self.assertRaisesRegex(zg.Invalid, "trust"):
      self.run_action("enable", source=self.source, id="test", trust=None)
    self.update("1.1.0")
    self.run_action("refresh", source=self.source)
    with self.assertRaisesRegex(zg.Invalid, "trust"):
      self.run_action("install", source=self.source, id="test", trust=None)
    self.assertFalse(self.run_action()["installed"][0]["enabled"])

  def test_issue_availability_is_host_metadata(self):
    self.assertTrue(zg.issues_enabled("github", {"has_issues": True}))
    self.assertFalse(zg.issues_enabled("github", {"has_issues": True, "archived": True}))
    self.assertFalse(zg.issues_enabled("github", {"has_issues": "true"}))
    self.assertTrue(zg.issues_enabled("gitlab", {"issues_access_level": "enabled"}))
    for level in ("disabled", "private", None):
      self.assertFalse(zg.issues_enabled("gitlab", {"issues_access_level": level, "issues_enabled": True}))
    self.data["branch"] = zg.encode({"commit": {"sha": "a" * 40}})
    def get(url, *_):
      if url.endswith("/example/ZeroG"):
        raise zg.Invalid("rate limited")
      return self.data[url.split("/")[-1]]
    source = zg.catalog("github", "example/ZeroG", "branch", get)
    self.assertFalse(source["issuesEnabled"])
    self.assertTrue(source["packages"])

  def test_gitlab_pin(self):
    self.data["issues?per_page=1"] = b"[]"
    self.data["branch"] = zg.encode({"commit": {"id": "a" * 40}})
    urls = []
    def get(url, *_):
      urls.append(url)
      return self.data[url.split("/")[-1]]
    source = zg.catalog("gitlab", "group/team/ZeroG", "branch", get)
    self.assertIn("/projects/group%2Fteam%2FZeroG/repository/branches/branch", urls[0])
    self.assertIn("/-/raw/" + "a" * 40 + "/zerog.json", urls[1])
    self.assertEqual(urls[2], "https://gitlab.com/api/v4/projects/group%2Fteam%2FZeroG/issues?per_page=1")
    self.assertTrue(source["issuesEnabled"])
    self.assertEqual(source["host"], "gitlab")

  def test_catalog_only_loads_image_support_for_verified_previews(self):
    import io
    source = self.state["sources"][-1]
    index = zg.decode(self.data["zerog.json"])
    with mock.patch.dict("sys.modules", {"PIL": None}):
      checked = zg.read_catalog(dict(source), index, self.fail)
      self.assertEqual([p["pictures"] for p in checked["packages"]], [[], [], []])
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (32, 32)).save(buf, "PNG")
    raw = buf.getvalue()
    name = "pictures/preview.png"
    module = index["modules"][0]
    module["pictures"] = [name]
    module["files"].append({"path": name, "size": len(raw), "sha256": zg.digest(raw)})
    with mock.patch.dict("sys.modules", {"PIL": None}), self.assertRaisesRegex(zg.Invalid, "Preview integrity"):
      zg.read_catalog(dict(source), index, lambda *_: bytes(len(raw)))
    checked = zg.read_catalog(dict(source), index, lambda *_: raw)
    self.assertTrue(checked["packages"][0]["pictures"][0].startswith("data:image/webp;base64,"))

  def test_audio_validation_without_image_support(self):
    import io
    from openpilot.starpilot.galaxy.zerog_source import validate_payload
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
      wav.setparams((1, 2, 48000, 0, "NONE", ""))
      wav.writeframes(bytes(8))
    with mock.patch.dict("sys.modules", {"PIL": None}):
      validate_payload("extension/engage.wav", buf.getvalue())
      with self.assertRaisesRegex(ValueError, "Invalid module asset"):
        validate_payload("extension/engage.wav", buf.getvalue()[:-2])

  def test_independent_theme_and_sound(self):
    packages = {p["id"]: p for p in self.state["sources"][0]["packages"]}
    self.assertEqual(packages["starboard"]["kind"], "Theme")
    self.assertEqual(packages["sad-trombone"]["kind"], "Sound")
    self.assertEqual(packages["dodge-intrepid"]["kind"], "Port")

  def test_watch_does_not_install_source(self):
    with mock.patch.object(zg.compat, "local_reader", return_value=lambda *args: ""):
      self.run_action("track", source=self.source, id="source")
    self.assertFalse(runtime.active(self.root))
    self.assertFalse((self.root / "opendbc_repo").exists())
    self.assertTrue(self.state["installed"][0]["enabled"])

  def test_selected_port_must_be_deselected(self):
    self.run_action("install", source=self.source, id="vehicle")
    current = runtime.active(self.root)["vehicle.json"]
    with self.assertRaisesRegex(zg.Invalid, "Auto"):
      zg.manage({"action": "reset", "revision": self.state["revision"]}, lambda: True, lambda: None, self.root,
                selection=lambda: mock.Mock(platform=current["platform"], valid=True, readable=True))
    self.assertEqual(runtime.active(self.root)["vehicle.json"], current)

  def test_experimental_is_required_and_strict(self):
    item = zg.decode(self.data["zerog.json"])["modules"][0]
    item.pop("experimental")
    source = self.state["sources"][-1]
    for invalid in (item, *(dict(item, experimental=value) for value in (None, "false", "true", 0, 1))):
      with self.assertRaisesRegex(zg.Invalid, "experimental"):
        zg.package(source, invalid)
    for value in (True, False):
      self.assertIs(zg.package(source, dict(item, experimental=value))["experimental"], value)

  def test_beta_and_experimental_need_explicit_consent(self):
    data = zg.decode(self.data["zerog.json"])
    pkg = data["modules"][0]
    pkg.update(channel="beta", experimental=True)
    self.data["zerog.json"] = zg.encode(data)
    self.run_action("refresh", source=self.source)
    args = {"source": self.source, "id": "vehicle"}
    with self.assertRaisesRegex(zg.Invalid, "beta"):
      self.run_action("install", **args)
    with self.assertRaisesRegex(zg.Invalid, "experimental"):
      self.run_action("install", beta=True, experimental="true", **args)
    self.run_action("install", beta=True, experimental=True, **args)
    self.run_action("disable", **args)
    with self.assertRaisesRegex(zg.Invalid, "experimental"):
      self.run_action("enable", beta=True, **args)
    self.assertFalse(self.run_action()["installed"][0]["enabled"])
    pkg.pop("channel")
    pkg["version"] = "1.1.0-beta.1"
    self.assertEqual(zg.package(self.state["sources"][0], pkg)["channel"], "beta")
    pkg["channel"] = "stable"
    with self.assertRaisesRegex(zg.Invalid, "channel"):
      zg.package(self.state["sources"][0], pkg)

  def test_shared_package_must_match_owner_commit_branch_and_id(self):
    url = "https://github.com/example/ZeroG/tree/" + "1" * 40 + "/modules/test#zerog=branch"
    args = {"host": "github", "ref": "example/branch", "commit": "1" * 40, "id": "test", "trust": "github.com/example/ZeroG@" + "1" * 40 + "#"}
    for link in (url.replace("example", "other"), url.replace("test", "vehicle"), url + "2", url.replace("1", "2")):
      with self.assertRaisesRegex(zg.Invalid, "link"):
        self.run_action("add", shared=link, **args)
    self.run_action("add", shared=url, **args)
    self.assertFalse(self.state["installed"])

  def test_module_preferences_are_scoped_validated_and_preserved(self):
    fields = [
      {"id": "showBadge", "label": "Show badge", "type": "toggle", "default": True},
      {"id": "color", "label": "Color", "type": "select", "choices": ["Red", "Blue"], "default": "Red"},
      {"id": "size", "label": "Size", "type": "slider", "min": 0, "max": 10, "step": 2, "default": 4},
    ]
    def catalog(version):
      self.update(version)
      data = zg.decode(self.data["zerog.json"])
      for mod in data["modules"][:2]:
        mod["settings"] = fields
      self.data["zerog.json"] = zg.encode(data)
      self.run_action("refresh", source=self.source)

    def settings(module="test"):
      return runtime.module_settings(module, source=self.source, root=self.root)

    catalog("1.1.0")
    item = {"id": "test", "source": self.source}
    self.run_action("install", **item)
    self.run_action("install", source=self.source, id="vehicle")
    before = self.state["revision"]
    self.run_action("setting", **item, key="showBadge", value=False)
    self.run_action("setting", **item, key="size", value=8)
    self.run_action("setting", **item, key="color", value="Blue")
    self.assertEqual(settings(), {"showBadge": False, "size": 8, "color": "Blue"})
    self.assertTrue(settings("vehicle")["showBadge"])
    self.assertEqual(runtime.module_settings("test", source="other", root=self.root), {})
    original = (self.root / "state.json").read_bytes()
    for key, value in [("size", True), ("size", 7), ("size", 12), ("color", "Green"), ("showBadge", 1), ("IsOnroad", False)]:
      with self.assertRaises(zg.Invalid):
        self.run_action("setting", **item, key=key, value=value)
    with self.assertRaisesRegex(zg.Invalid, "Reload"):
      self.run_action("setting", **item, key="size", value=2, revision=before)
    self.parked = False
    with self.assertRaisesRegex(zg.Invalid, "Park"):
      self.run_action("setting", **item, key="size", value=2)
    self.assertEqual((self.root / "state.json").read_bytes(), original)
    self.parked = True
    self.run_action("disable", **item)
    self.assertEqual(settings(), {})
    self.run_action("enable", **item)
    self.assertFalse(settings()["showBadge"])
    fields[2]["max"] = 6
    catalog("1.2.0")
    self.run_action("install", **item)
    self.assertEqual(settings(), {"showBadge": False, "size": 4, "color": "Blue"})
    self.run_action("uninstall", **item)
    self.assertEqual(settings(), {})
    self.run_action("install", **item)
    self.assertTrue(settings()["showBadge"])
    runtime.request_safe_mode(self.root)
    self.assertEqual(settings(), {})
    self.run_action()
    with self.assertRaisesRegex(zg.Invalid, "Safe Mode"):
      self.run_action("setting", **item, key="size", value=2)

  def test_modules_cannot_register_native_settings_or_unbounded_controls(self):
    toggle = {"type": "toggle", "id": "light", "label": "Light", "default": False}
    for bad in [[toggle, toggle], [dict(toggle, param="IsOnroad")], [dict(toggle, id="../escape")], [dict(toggle, type="html")],
                [dict(toggle, type="slider", min=0, max=10, step=0)], [dict(toggle, type="select", choices=["On", "On"])]]:
      with self.assertRaises(zg.Invalid):
        zg.settings_schema(bad)

  def test_existing_sticker_can_be_hidden_without_losing_theme(self):
    assets = {"theme.json": {"palette": {}}, "sticker.png": "a" * 64}
    item = {"enabled": True, "assets": assets, "settingValues": {"showSticker": False}}
    self.assertEqual(zg.resolve([item]), {"theme.json": assets["theme.json"]})
    item["settingValues"]["showSticker"] = True
    self.assertEqual(zg.resolve([item]), assets)

  def test_provider_requirement_never_switches_an_account_or_enables_with_pending_switch(self):
    from openpilot.starpilot.connect import provider
    data = zg.decode(self.data["zerog.json"])
    data["modules"][1]["requiredProvider"] = "konik"
    self.data["zerog.json"] = zg.encode(data)
    with self.assertRaisesRegex(zg.Invalid, "format 2"):
      self.run_action("refresh", source=self.source)
    data["format"] = 2
    data["modules"][1]["requiredProvider"] = "https://invalid.invalid"
    self.data["zerog.json"] = zg.encode(data)
    with self.assertRaisesRegex(zg.Invalid, "Unsupported cloud"):
      self.run_action("refresh", source=self.source)
    data["modules"][1]["requiredProvider"] = "konik"
    self.data["zerog.json"] = zg.encode(data)
    self.run_action("refresh", source=self.source)
    cloud = self.root / "connect"
    self.enterContext(mock.patch.object(provider, "root_path", return_value=cloud))
    item = {"source": self.source, "id": "test"}
    self.run_action("install", source=self.source, id="vehicle")
    with self.assertRaisesRegex(zg.Invalid, "Requires Konik"):
      self.run_action("install", **item)
    self.assertFalse(cloud.exists())
    for active, selected in [("comma", "konik"), ("konik", "comma")]:
      provider._write(cloud / "provider.json", {"active": active, "selected": selected, "requestedBoot": "old"})
      with self.assertRaisesRegex(zg.Invalid, "Requires Konik"):
        self.run_action("install", **item)
    provider._write(cloud / "provider.json", {"active": "konik", "selected": "konik", "requestedBoot": "old"})
    self.run_action("install", **item)
    self.assertIn("theme.json", runtime.active(self.root))
    self.assertIn("Konik", self.state["installed"][-1]["changes"][-1])
    self.run_action("disable", **item)
    provider._write(cloud / "switch.json", {"target": "comma"})
    with self.assertRaisesRegex(zg.Invalid, "Requires Konik"):
      self.run_action("enable", **item)
    (cloud / "switch.json").unlink()
    self.run_action("enable", **item)
    provider.select_provider("comma", provider.status()["revision"], lambda: True, boot=lambda: "old")
    self.assertIsNone(zg.native.activate(self.root))
    self.assertEqual(set(runtime.active(self.root)), {"vehicle.json"})
    self.assertFalse(self.run_action()["installed"][-1]["enabled"])
    self.assertEqual(provider.configuration()["selected"], "comma")

  def test_relationships_require_explicit_same_source_installs_and_atomic_changes(self):
    index = zg.decode(self.data["zerog.json"])
    index["format"] = 4
    theme = zg.lookup(index["modules"], "test")
    vehicle = zg.lookup(index["modules"], "vehicle")
    theme["depends"] = {"vehicle": vehicle["version"]}
    self.data["zerog.json"] = zg.encode(index)
    self.run_action("refresh", source=self.source)
    with self.assertRaisesRegex(zg.Invalid, "Requires vehicle"):
      self.run_action("install", source=self.source, id="test")
    self.run_action("install", source=self.source, id="vehicle")
    self.run_action("install", source=self.source, id="test")
    before = (self.root / "state.json").read_bytes()
    for action in ("uninstall", "disable"):
      with self.assertRaisesRegex(zg.Invalid, "Requires vehicle"):
        self.run_action(action, source=self.source, id="vehicle")
      self.assertEqual((self.root / "state.json").read_bytes(), before)
    self.run_action("disable", source=self.source, id="test")
    self.run_action("disable", source=self.source, id="vehicle")

  def test_dependency_checks_include_chains_cycles_conflicts_and_rollback(self):
    def package(key, **kwargs):
      return dict(source="local", id=key, kind="Theme", name=key, enabled=True, assets={}, version="1.0.0", **kwargs)
    a, b, c = package("a"), package("b", depends={"a": "1.0.0"}), package("c", depends={"b": "1.0.0"})
    self.assertFalse(zg.compat.relationship_issues([a, b, c]))
    for other in [dict(a, source="other"), dict(a, enabled=False), dict(a, version="2.0.0"), dict(a, kind="Source")]:
      self.assertEqual(set(zg.compat.relationship_issues([other, b, c])), {("local", "b"), ("local", "c")})
    with self.assertRaisesRegex(zg.Invalid, "Conflicts"):
      zg.resolve([a, dict(b, conflicts=["a"])])
    with self.assertRaises(zg.Invalid):
      zg.resolve([dict(a, depends={"c": "1.0.0"}), b, c])
    state = {"installed": [dict(a, enabled=False), b, c]}
    zg.native.restore_layers(state)
    self.assertFalse(any(p["enabled"] for p in state["installed"]))

  def test_relations_are_validated_and_not_silently_dropped_by_old_clients(self):
    index = zg.decode(self.data["zerog.json"])
    source = self.state["sources"][-1]
    item = zg.lookup(index["modules"], "test")
    for invalid in [{"depends": {"test": "1.0.0"}}, {"depends": {"car": "latest"}}, {"conflicts": [1]},
                    {"depends": {"other": "1.0.0"}, "conflicts": ["other"]}, {"conflicts": ["a", "a"]}]:
      with self.assertRaises(zg.Invalid):
        zg.package(source, {**item, **invalid})
    item["conflicts"] = ["vehicle"]
    with self.assertRaisesRegex(zg.Invalid, "format 4"):
      zg.read_catalog(source, index, None)
