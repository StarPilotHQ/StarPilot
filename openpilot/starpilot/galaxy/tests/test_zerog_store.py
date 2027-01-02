from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from openpilot.starpilot import zerog as runtime
from openpilot.starpilot.analytics import report, settings
from openpilot.starpilot.galaxy import zerog_popularity as popularity
from openpilot.starpilot.galaxy import zerog as zg, zerog_featured as featured, zerog_store as store, zerog_trust as trust


class TestZeroGStore(TestCase):
  def setUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    self.key = Ed25519PrivateKey.generate()
    public = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    self.enterContext(mock.patch.object(store, "PUBLIC_KEY", public))
    self.fetch = self.enterContext(mock.patch.object(store, "download"))
    self.directory = self.enterContext(mock.patch.object(store, "resource", side_effect=OSError("No public directory")))
    self.ranking = self.enterContext(mock.patch.object(popularity, "resource", side_effect=OSError("No rankings")))
    self.enterContext(mock.patch.object(runtime, "ROOT", self.root))
    self.theme = zg.encode({"palette": {"text": "#FFFF00FF", "cardFill": "#974FD3FF", "cardBorder": "#101010FF"}})
    self.pkg = {"id": "sample", "experimental": False, "name": "Sample", "version": "1.0.0", "author": "Test", "description": "Test",
                "files": [{"path": "theme.json", "size": len(self.theme), "sha256": zg.digest(self.theme)}]}
    self.source = {"host": "gitlab", "project": "someone/ZeroG", "commit": "2" * 40, "branch": "main"}
    self.sid = trust.key("gitlab", "someone/ZeroG", "main")

  def release(self, revision, pkg=None):
    pkg = self.pkg if pkg is None else pkg
    entry = dict(self.source, packages={pkg["id"]: {"version": pkg["version"], "sha256": zg.digest(zg.encode(pkg))}})
    index = zg.encode({"name": "Reviewed", "format": 1, "modules": [pkg, dict(pkg, id="unlisted")]})
    return trust.signed_catalog([entry], lambda *_: index, self.key, revision)

  def page(self, action=None, *, allowed=lambda: True, get=None, **args):
    if action:
      args.setdefault("revision", self.page()["revision"])
    return zg.manage(dict(args, action=action) if action else None, allowed, lambda: None, self.root, fetch=get)

  def test_rankings_survive_offline_and_invalid_refresh_without_changing_approval(self):
    self.fetch.return_value = self.release(1)
    before = self.page("refreshStore")
    self.assertNotIn("activeDevices", before["sources"][0]["packages"][0])
    key = popularity.key(self.sid, "sample")
    self.ranking.side_effect = None
    self.ranking.return_value = zg.encode({"updated": 123, "packages": {key: [25, -2]}})
    page = self.page("refreshStore")
    self.ranking.assert_called_with(popularity.URL, popularity.MAX_SIZE, timeout=2)
    self.assertEqual(page["revision"], before["revision"])
    package = page["sources"][0]["packages"][0]
    self.assertEqual((package["activeDevices"], package["weeklyChange"]), (25, -2))
    self.assertTrue(package["trusted"])
    for raw in (b"{}", b"x" * (popularity.MAX_SIZE + 1), zg.encode({"updated": 122, "packages": {}}),
                *(zg.encode({"updated": 124, "packages": {key: counts}}) for counts in ([True, 1], [3, 4], [0, 0], [3, 1.5]))):
      self.ranking.return_value = raw
      self.assertEqual(self.page("refreshStore")["sources"], page["sources"])
    self.ranking.side_effect = TimeoutError()
    self.assertEqual(self.page("refreshStore")["sources"], page["sources"])
    self.ranking.reset_mock()
    (self.root / popularity.CACHE).write_bytes(b"broken")
    self.assertEqual(self.page()["sources"], before["sources"])
    self.ranking.assert_not_called()

  def test_public_install_reports_one_version_independent_field(self):
    self.fetch.return_value = self.release(1)
    self.page("refreshStore")
    args = {"id": "sample", "source": self.sid}
    self.page("install", get=mock.Mock(return_value=self.theme), trust="gitlab.com/someone/ZeroG@" + "2" * 40 + "#sample", **args)
    key = popularity.key(self.sid, "sample")
    self.assertRegex(key, "^[a-f0-9]{24}$")
    with mock.patch.object(settings, "_owner_rows", return_value=[]):
      fields = settings.collect_settings(None, None)
    payload = report.build_payload({"dongle_id": "test"}, fields, 1).decode()
    self.assertIn("setting_zerog_" + key + "=1.0", payload)
    self.assertNotIn("sample", payload)
    self.assertNotIn(self.sid, payload)
    self.fetch.return_value = self.release(2, dict(self.pkg, version="1.1.0"))
    self.page("refreshStore")
    self.assertEqual(popularity.active_keys(), {key})
    self.page("disable", **args)
    self.assertFalse(popularity.active_keys())

  def test_usage_fields_fit_existing_stats_limits(self):
    with mock.patch.object(settings, "MAX_FIELDS", 1):
      fields = settings._fields([], modules={"b" * 24, "a" * 24})
      self.assertTrue(fields["settings_truncated"])
      self.assertEqual([k for k in fields if k.startswith("setting_zerog_")], ["setting_zerog_" + "a" * 24])
    with mock.patch.object(settings, "MAX_BYTES", 135):
      fields = settings._fields([], modules={"a" * 24})
      self.assertTrue(fields["settings_truncated"])
      self.assertFalse(any(k.startswith("setting_zerog_") for k in fields))

  def test_only_enabled_public_packages_count(self):
    def catalog(sid, host="github", **extra):
      raw = zg.encode(dict(id=sid, host=host, packages=[{"id": "same"}], **extra))
      ref = zg.digest(raw)
      (self.root / (ref + ".json")).write_bytes(raw)
      return ref
    sources = [catalog("public"), catalog("local", "local"), catalog("private", private=True), catalog("port")]
    items = [{"id": "same", "source": s, "name": "Sample", "kind": "Theme", "enabled": True} for s in ("public", "local", "private")]
    items.extend([dict(items[0], source="port", kind="Port", slot="running"), dict(items[0], kind="Source", source="port")])
    (self.root / "state.json").write_bytes(zg.encode({"sources": sources, "installed": items, "active": {}}))
    public = popularity.key("public", "same")
    with mock.patch.dict(os.environ, STARPILOT_ZEROG_SLOT="pending"):
      self.assertEqual(popularity.active_keys(), {public})
    with mock.patch.dict(os.environ, STARPILOT_ZEROG_SLOT="running"):
      self.assertEqual(popularity.active_keys(), {public, popularity.key("port", "same")})
    (self.root / "safe-mode").touch()
    self.assertFalse(popularity.active_keys())
    (self.root / "safe-mode").unlink()
    (self.root / (sources[0] + ".json")).write_bytes(b"{}")
    self.assertFalse(popularity.active_keys())

  def test_personal_sim_refresh_and_install_with_cellular_metered_on(self):
    from openpilot.cereal import messaging
    from openpilot.common.esim.base import WEBBING_ICCID_PREFIX
    from openpilot.common.hardware import HARDWARE
    from openpilot.starpilot.galaxy import companion
    from openpilot.starpilot.software import zerog_policy as policy

    self.enterContext(mock.patch.object(policy, "Path")).return_value.exists.return_value = True
    state = messaging.new_message("deviceState", valid=True)
    state.deviceState.networkType = "cell4G"
    state.deviceState.networkMetered = True
    sim = self.enterContext(mock.patch.object(HARDWARE, "get_sim_info", return_value={"sim_id": "personal"}))
    self.enterContext(mock.patch.object(companion, "phone_uplink_active", return_value=False))
    self.enterContext(mock.patch.object(zg, "ROOT", self.root))
    self.enterContext(mock.patch.object(messaging, "sub_sock"))
    self.enterContext(mock.patch.object(policy, "time")).monotonic.return_value = state.logMonoTime / 1e9
    self.enterContext(mock.patch.object(messaging, "recv_one", return_value=state))
    self.enterContext(mock.patch.object(messaging, "recv_one_or_none", return_value=state))
    self.assertTrue(policy.Connection().allowed())
    defer_upload = policy.transfer_guard()
    self.assertTrue(defer_upload())

    self.fetch.return_value = self.release(1)
    self.feature(["owner/ZeroG"])
    opener = self.enterContext(mock.patch.object(zg, "build_opener")).return_value
    opener.open.side_effect = [BytesIO(data) for data in [*self.repository().side_effect, self.theme]]
    source, = self.page("refreshStore", get=zg.download)["sources"]
    args = {"id": "sample", "source": source["id"], "trust": "github.com/owner/ZeroG@" + "a" * 40 + "#sample"}
    self.assertFalse((self.root / "download-usage.json").exists())
    sim.return_value = {"sim_id": WEBBING_ICCID_PREFIX + "123"}
    budget = zg.download_budget(self.root)
    budget.reserve(budget.limit)
    with self.assertRaisesRegex(zg.DownloadBlocked, "Prime"):
      self.page("install", get=zg.download, **args)
    self.assertFalse(self.page()["installed"])
    sim.return_value = {"sim_id": "personal"}
    installed, = self.page("install", get=zg.download, **args)["installed"]
    self.assertEqual(installed["id"], "sample")

  def test_connection_error_survives_catalog_refresh(self):
    self.fetch.side_effect = zg.DownloadBlocked("Metered")
    with self.assertRaisesRegex(zg.DownloadBlocked, "Metered"):
      self.page("refreshStore")
    self.fetch.side_effect = None
    self.fetch.return_value = self.release(1)
    self.feature(["owner/ZeroG"])
    with self.assertRaisesRegex(zg.DownloadBlocked, "Metered"):
      self.page("refreshStore", get=mock.Mock(side_effect=zg.DownloadBlocked("Metered")))

  def test_add_update_remove_without_software_update(self):
    old = self.page()
    self.assertTrue(old["storeDue"])
    self.fetch.assert_not_called()
    self.fetch.return_value = self.release(1)
    page = self.page("refreshStore")
    self.assertFalse(page["storeDue"])
    self.assertNotEqual(old["revision"], page["revision"])
    self.assertFalse((self.root / "state.json").exists())
    source, = page["sources"]
    self.assertTrue(source["default"])
    package, = source["packages"]
    self.assertEqual(package["id"], "sample")
    self.assertTrue(package["trusted"])
    self.assertNotIn(b"unlisted", self.fetch.return_value)
    args = {"id": "sample", "source": self.sid}
    with self.assertRaisesRegex(zg.Invalid, "trust"):
      self.page("install", **args)
    get = mock.Mock(return_value=self.theme)
    page = self.page("install", get=get, trust="gitlab.com/someone/ZeroG@" + "2" * 40 + "#sample", **args)
    self.assertEqual(get.call_args.args[0], zg.raw_url(self.source, "modules/sample/files/theme.json"))
    self.assertTrue(page["installed"][0]["trusted"])
    self.source["commit"] = "3" * 40
    self.fetch.return_value = self.release(2, dict(self.pkg, version="1.1.0"))
    updated = self.page("refreshStore")
    self.assertEqual(updated["sources"][0]["packages"][0]["version"], "1.1.0")
    self.assertFalse(updated["installed"][0]["trusted"])
    self.assertEqual(updated["installed"][0]["version"], "1.0.0")
    with self.assertRaisesRegex(zg.Invalid, "Catalog changed"):
      self.page("disable", revision=page["revision"], **args)
    self.fetch.return_value = trust.signed_catalog([], None, self.key, 3)
    retired = self.page("refreshStore")
    self.assertFalse(retired["sources"][0]["packages"])
    self.assertTrue(retired["installed"][0]["enabled"])
    self.assertFalse(self.page("uninstall", **args)["installed"])

  def test_reviewed_package_overlays_manual_repo_without_trusting_other_packages(self):
    head = "a" * 40
    index = {"format": 1, "name": "Test", "modules": [dict(self.pkg, version="2.0.0"), dict(self.pkg, id="other")]}
    get = mock.Mock(side_effect=[zg.NotFound("No such repo"), zg.encode({"commit": {"id": head}}), zg.encode(index),
                                b"[]"])
    self.page("add", host="gitlab", ref="someone/main", trust=f"gitlab.com/someone/ZeroG@{head}#", get=get)
    self.fetch.return_value = self.release(1)
    source, = self.page("refreshStore")["sources"]
    self.assertFalse(source["default"])
    self.assertEqual(source["commit"], head)
    reviewed, other = source["packages"]
    self.assertEqual((reviewed["trusted"], reviewed["version"], reviewed["commit"]), (True, "1.0.0", self.source["commit"]))
    self.assertFalse(other["trusted"])
    self.fetch.return_value = trust.signed_catalog([], None, self.key, 2)
    manual, = self.page("refreshStore")["sources"]
    self.assertEqual(manual["packages"][0]["version"], "2.0.0")
    self.assertFalse(any(p["trusted"] for p in manual["packages"]))

  def test_offline_tampered_replayed_and_damaged_cache(self):
    raw = self.release(10)
    self.fetch.return_value = raw
    good = self.page("refreshStore")
    cache = self.root / store.CACHE
    self.assertEqual(self.page("refreshStore")["revision"], good["revision"])
    for response in (OSError(), raw.replace(b"Sample", b"Broken"), self.release(9),
                     self.release(10, dict(self.pkg, version="1.1.0")), b"x" * (store.MAX_SIZE + 1), b"{}"):
      self.fetch.side_effect = [response]
      with self.assertRaisesRegex(zg.Invalid, "saved packages"):
        self.page("refreshStore")
      self.assertEqual(cache.read_bytes(), raw)
      self.assertEqual(self.page()["sources"], good["sources"])
    with mock.patch.object(store.time, "time", return_value=cache.stat().st_mtime + store.REFRESH_SECONDS):
      self.assertTrue(self.page()["storeDue"])
    cache.write_bytes(b"bad")
    self.assertTrue(self.page()["storeDue"])
    self.assertEqual(self.page()["sources"][0]["project"], "firestar5683/ZeroG")

  def test_parked_session_required_and_hidden_sources_stay_hidden(self):
    raw = self.release(1)
    self.fetch.return_value = raw
    with self.assertRaises(zg.Invalid):
      self.page("refreshStore", allowed=lambda: False)
    self.fetch.assert_not_called()
    with self.assertRaises(zg.Invalid):
      self.page("refreshStore", allowed=mock.Mock(side_effect=[True, False]))
    self.assertFalse((self.root / store.CACHE).exists())
    self.page("refreshStore")
    self.page("remove", source=self.sid)
    self.fetch.return_value = self.release(2)
    self.assertFalse(self.page("refreshStore")["sources"])
    runtime.request_safe_mode(self.root)
    self.fetch.reset_mock()
    with self.assertRaises(zg.Invalid):
      self.page("refreshStore")
    self.fetch.assert_not_called()

  def test_signed_listing_cannot_grant_native_access(self):
    source = dict(self.pkg, base="a" * 40, files=[dict(self.pkg["files"][0], path="opendbc_repo/opendbc/car/values.py")])
    row = dict(self.source, index={"format": 1, "name": "Sample", "modules": [source]}, pictures={}, native={"dashcam": True})
    body = {"schema": 1, "revision": 1, "sources": [row]}
    self.fetch.return_value = zg.encode(dict(body, signature=self.key.sign(zg.encode(body)).hex()))
    package, = self.page("refreshStore")["sources"][0]["packages"]
    self.assertEqual(package["kind"], "Source")
    with self.assertRaisesRegex(zg.Invalid, "tracked"):
      self.page("install", id="sample", source=self.sid)

  def feature(self, repos=(), packages=()):
    self.directory.side_effect = None
    self.directory.return_value = zg.encode({"Whitelisted Repos": list(repos), "Whitelisted Packages": list(packages)})

  def repository(self, commit="a", name="First", extra=()):
    return mock.Mock(side_effect=[zg.encode({"default_branch": "main"}), zg.encode({"commit": {"sha": commit * 40}}),
                                  zg.encode({"name": name, "format": 1, "modules": [self.pkg, dict(self.pkg, id="other"), *extra]})])

  def test_support_rows_exclude_secrets_disabled_and_tracking_only(self):
    self.root.mkdir(exist_ok=True)
    item = {"id": "addon", "name": "private", "version": "1.0.0", "enabled": True, "source": "private", "kind": "Port",
            "settingValues": {"url": "secret"}, "discord": "private"}
    state = self.root / "state.json"
    state.write_bytes(zg.encode({"installed": [item, dict(item, enabled=False), dict(item, kind="Source")], "sources": [], "active": {}}))
    self.assertEqual(zg.support_rows(self.root), [{"label": "addon", "value": "v1.0.0 · enabled"}])
    state.write_bytes(b"{")
    self.assertEqual(zg.support_rows(self.root)[0]["value"], "Unavailable")
    (self.root / "safe-mode").touch()
    self.assertEqual(zg.support_rows(self.root)[0]["value"], "ZeroG safe mode")

  def test_author_contact_is_optional_listing_metadata(self):
    index = {"name": "List", "format": 1, "modules": [self.pkg], "discord": {"sample": "dev.name_1", "other": "other"},
             "issues": {"sample": True, "other": True}}
    selected = featured.selected_index(index, {"sample"})
    self.assertEqual(selected["discord"], {"sample": "dev.name_1"})
    package, = zg.parse_catalog(self.source.copy(), selected)["packages"]
    self.assertEqual(package["discord"], "dev.name_1")
    self.assertTrue(package["issues"])
    self.assertEqual(selected["issues"], {"sample": True})
    selected["issues"]["sample"] = "https://invalid"
    self.assertNotIn("issues", zg.parse_catalog(self.source.copy(), selected)["packages"][0])
    self.assertEqual(package["manifest"], zg.digest(zg.encode(self.pkg)))
    for contact in (None, [], "@handle", "dev..name", "x", "z" * 33, "https://invalid", "<@123>"):
      selected["discord"]["sample"] = contact
      self.assertNotIn("discord", zg.parse_catalog(self.source.copy(), selected)["packages"][0])

  def test_experimental_declaration_is_required_and_preserves_starter_approvals(self):
    item = self.pkg.copy()
    item.pop("experimental")
    index = {"name": "Test", "format": 1, "modules": [item]}
    row = dict(self.source, index=index, pictures={})
    with self.assertRaisesRegex(zg.Invalid, "experimental"):
      store.parse_source(row)
    sha = zg.digest(zg.encode(item))
    pin = {"version": item["version"], "sha256": sha, "experimental": False}
    entries = [dict(self.source, packages={"sample": pin})]
    with mock.patch.object(trust, "pins", return_value=entries):
      pkg, = store.parse_source(row)["packages"]
      self.assertIs(pkg["experimental"], False)
      self.assertEqual(pkg["manifest"], sha)
      compiled = trust.compile_catalog(entries, lambda *_: zg.encode(index))
      self.assertEqual(compiled[self.sid]["packages"], [pkg])
      with self.assertRaisesRegex(zg.Invalid, "experimental"):
        store.parse_source(dict(row, index=dict(index, modules=[dict(item, name="Changed")])))
    selected = featured.selected_index(dict(index, experimental={"sample": False}), {"sample"})
    pkg, = zg.parse_catalog(self.source.copy(), selected)["packages"]
    self.assertIs(pkg["experimental"], False)
    self.assertEqual(pkg["manifest"], sha)
    for bad in (True, "false", 0, None):
      with self.assertRaisesRegex(zg.Invalid, "experimental"):
        zg.parse_catalog(self.source.copy(), dict(selected, experimental={"sample": bad}))
    with self.assertRaisesRegex(zg.Invalid, "Conflicting experimental"):
      zg.parse_catalog(self.source.copy(), dict(selected, modules=[self.pkg]))

  def test_whitelist_syntax(self):
    self.feature(["someone/ZeroG", "gitlab:group/team/ports@beta"],
                 ["someone/ignored", "developer/one", "developer/ZeroG#two", "owner/repo/one", "https://gitlab.com/org/other#addon"])
    self.assertEqual(featured.selections(self.directory.return_value), {
      ("github", "someone/ZeroG", ""): None, ("gitlab", "group/team/ports", "beta"): None,
      ("github", "developer/ZeroG", ""): {"one", "two"}, ("github", "owner/repo", ""): {"one"},
      ("gitlab", "org/other", ""): {"addon"},
    })
    for bad in ("../secret", "https://example.org/owner/project#package", "owner/repo#../file", "owner", "owner/repo#"):
      self.feature(packages=[bad])
      with self.assertRaises(zg.Invalid):
        featured.selections(self.directory.return_value)

  def test_feature_entire_repo_then_one_package_without_installer_privileges(self):
    self.fetch.return_value = self.release(1)
    self.feature(["owner/ZeroG"])
    get = self.repository()
    page = self.page("refreshStore", get=get)
    self.directory.assert_called_once_with(featured.URL, 64 * 1024)
    self.assertEqual(get.call_args_list[0].args[0], "https://api.github.com/repos/owner/ZeroG")
    self.assertTrue(all(not call.kwargs for call in get.call_args_list))
    source, = page["sources"]
    self.assertTrue(source["default"])
    self.assertEqual([p["id"] for p in source["packages"]], ["sample", "other"])
    self.assertFalse(any(p["trusted"] for p in source["packages"]))
    self.assertEqual(self.page()["revision"], page["revision"])
    self.assertFalse(page["installed"])
    args = {"id": "sample", "source": source["id"]}
    with self.assertRaisesRegex(zg.Invalid, "trust"):
      self.page("install", **args)
    page = self.page("install", get=mock.Mock(return_value=self.theme), trust="github.com/owner/ZeroG@" + "a" * 40 + "#sample", **args)
    self.feature(packages=["owner/other"])
    narrowed = self.page("refreshStore", get=mock.Mock(side_effect=OSError()))
    self.assertNotEqual(narrowed["revision"], page["revision"])
    self.assertEqual([p["id"] for p in self.page()["sources"][0]["packages"]], ["other"])
    self.assertEqual(narrowed["installed"][0]["id"], "sample")
    self.assertTrue(narrowed["installed"][0]["enabled"])
    with self.assertRaisesRegex(zg.Invalid, "Catalog changed"):
      self.page("uninstall", revision=page["revision"], **args)
    self.feature()
    retired = self.page("refreshStore", get=mock.Mock(side_effect=AssertionError()))
    self.assertFalse(retired["sources"][0]["packages"])
    self.assertFalse(self.page("uninstall", **args)["installed"])

  def test_feature_filters_before_previews_and_reuses_unchanged_commits(self):
    self.fetch.return_value = self.release(1)
    self.feature(packages=["owner/sample", "owner/sample"])
    get = self.repository(extra=[{"id": "broken"}])
    page = self.page("refreshStore", get=get)
    self.assertEqual([p["id"] for p in page["sources"][0]["packages"]], ["sample"])
    self.assertEqual(get.call_count, 3)
    again = self.repository()
    same = self.page("refreshStore", get=again)
    self.assertEqual(again.call_count, 2)
    self.assertEqual(same["revision"], page["revision"])
    changed = self.page("refreshStore", get=self.repository("b"))
    self.assertNotEqual(page["revision"], changed["revision"])
    self.assertEqual(changed["sources"][0]["commit"], "b" * 40)
    self.page("remove", source=changed["sources"][0]["id"])
    self.assertFalse(self.page("refreshStore", get=self.repository())["sources"])

  def test_issues_follow_repo_settings_without_a_package_update(self):
    self.fetch.return_value = self.release(1)
    self.feature(["owner/ZeroG"])
    for enabled in (True, False):
      get = mock.Mock(side_effect=[zg.encode({"default_branch": "main", "has_issues": enabled}),
                                   zg.encode({"commit": {"sha": "a" * 40}}),
                                   zg.encode({"name": "Example", "format": 1, "modules": [self.pkg]})])
      self.page("refreshStore", get=get)
      self.assertIs(self.page()["sources"][0]["issuesEnabled"], enabled)
      self.assertEqual(get.call_count, 3 if enabled else 2)

  def test_bad_whitelist_cannot_replace_good_list_or_override_trust(self):
    self.fetch.return_value = self.release(1)
    self.feature(["gitlab:someone/ZeroG@main"])
    get = mock.Mock(side_effect=[zg.encode({"commit": {"id": "c" * 40}}), b"[]",
                                 zg.encode({"format": 1, "name": "Repo", "modules": [self.pkg, dict(self.pkg, id="extra")]})])
    page = self.page("refreshStore", get=get)
    self.assertEqual([p["trusted"] for p in page["sources"][0]["packages"]], [True, False])
    for raw in (b"{}", b"bad", b'{"Whitelisted Repos":[],"Whitelisted Packages":[],"trusted":true}'):
      self.directory.return_value = raw
      with self.assertRaisesRegex(zg.Invalid, "saved listings"):
        self.page("refreshStore", get=get)
      self.assertEqual(page["sources"], self.page()["sources"])
    self.feature(["gitlab:someone/ZeroG@main"])
    get = mock.Mock(side_effect=[zg.encode({"commit": {"id": "d" * 40}}), b"[]",
                                 zg.encode({"format": 1, "name": "Repo", "modules": [dict(self.pkg, version="2.0.0")]})])
    changed = self.page("refreshStore", get=get)
    self.assertFalse(changed["sources"][0]["packages"][0]["trusted"])


  def test_first_refresh_limits_offline_starters_and_continues_other_repos(self):
    self.fetch.return_value = self.release(1)
    self.feature(packages=["gitlab:someone/ZeroG#other", "owner/sample"])
    get = self.repository()

    def partial(url, *args):
      if "gitlab.com" in url:
        raise OSError()
      return get(url, *args)

    data = self.page("refreshStore", get=partial)
    self.assertEqual(data["featuredFailures"], ["someone/ZeroG"])
    self.assertEqual([s["project"] for s in data["sources"]], ["owner/ZeroG"])
    self.assertEqual([p["id"] for p in data["sources"][0]["packages"]], ["sample"])
    self.assertEqual(data["sources"], self.page()["sources"])

  def test_first_refresh_offline_retains_only_selected_starters(self):
    self.fetch.return_value = self.release(1)
    self.feature(packages=["gitlab:someone/ZeroG#sample"])
    offline = mock.Mock(side_effect=OSError())
    data = self.page("refreshStore", get=offline)
    source, = data["sources"]
    self.assertEqual([p["id"] for p in source["packages"]], ["sample"])
    self.assertTrue(source["packages"][0]["trusted"])
    self.assertEqual(data["revision"], self.page("refreshStore", get=offline)["revision"])
    self.assertEqual(data["sources"], self.page()["sources"])
