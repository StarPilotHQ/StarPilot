from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from openpilot.starpilot import zerog as runtime
from openpilot.starpilot.galaxy import zerog as zg, zerog_store as store, zerog_trust as trust


class TestZeroGStore(TestCase):
  def setUp(self):
    self.root = Path(self.enterContext(TemporaryDirectory()))
    self.key = Ed25519PrivateKey.generate()
    public = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    self.enterContext(mock.patch.object(store, "PUBLIC_KEY", public))
    self.fetch = self.enterContext(mock.patch.object(store, "download"))
    self.theme = zg.encode({"palette": {"text": "#FFFF00FF", "cardFill": "#974FD3FF", "cardBorder": "#101010FF"}})
    self.pkg = {"id": "sample", "name": "Sample", "version": "1.0.0", "author": "Test", "description": "Test",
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
    args = dict(id="sample", source=self.sid)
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
    get = mock.Mock(side_effect=[zg.NotFound("No such repo"), zg.encode({"commit": {"id": head}}), zg.encode(index)])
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
