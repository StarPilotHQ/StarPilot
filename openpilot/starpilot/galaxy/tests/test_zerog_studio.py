import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from openpilot.starpilot.galaxy import zerog as zg
from openpilot.starpilot.galaxy.tests import test_zerog as fixtures
from openpilot.starpilot.galaxy.tests.test_zerog_extensions import module, package
from openpilot.starpilot.software import zerog_extensions as ext, zerog_services as services, zerog_plan as plan


@pytest.fixture
def repo():
  case = fixtures.TestZeroG()
  case.setUp()
  try:
    yield case
  finally:
    case.doCleanups()


@pytest.mark.parametrize("version,pin,ok", [
  ("1.7.0", "^1.0.0", True), ("2.0.0", "^1.0.0", False), ("0.3.0", "^0.2.0", False), ("0.2.1", "^0.2.0", True),
  ("1.3.0", "~1.2.0", False), ("1.2.9", "~1.2.0", True), ("1.2.9-beta", "~1.2.0", False), ("1.0.0", "1.0.1", False),
])
def test_versions(version, pin, ok):
  assert plan.matches(version, pin) is ok


def test_minimum_zerog_level(repo):
  from pathlib import Path
  api = zg.decode((Path(zg.__file__).parents[1] / "zerog_api.json").read_bytes())
  assert api["Level"] == plan.FORMAT
  index = zg.decode(repo.data["zerog.json"])
  item = zg.lookup(index["modules"], "test")
  for level in (False, 0, "18", plan.FORMAT + 1):
    with pytest.raises(zg.Invalid, match="ZeroG level"):
      zg.package({}, dict(item, minZeroG=level))
  item["minZeroG"] = plan.FORMAT
  with pytest.raises(zg.Invalid, match="Regenerate"):
    zg.parse_catalog(dict(repo.state["sources"][-1]), index)


def test_edition_and_transaction(repo):
  index = zg.decode(repo.data["zerog.json"])
  theme = zg.lookup(index["modules"], "test")
  theme.update(depends={"vehicle": "^1.0.0"}, optionalDepends={"sound": "~0.1.0"})
  with pytest.raises(zg.Invalid, match="format 12"):
    zg.parse_catalog(dict(repo.state["sources"][-1]), dict(index, format=11))
  index["modules"].remove(theme)
  index["editions"] = [{"format": 12, "modules": [theme]}, {"format": zg.plan.FORMAT + 1, "modules": [{"id": "future"}]}]
  repo.data["zerog.json"] = zg.encode(index)
  repo.run_action("refresh", source=repo.source)
  assert repo.state["sources"][-1]["unsupported"] == 1
  assert repo.state["sources"][-1]["nextLevel"] == repo.state["zeroGLevel"] + 1
  with pytest.raises(zg.Invalid, match=f"ZeroG level {plan.FORMAT + 1}.*Update StarPilot"):
    zg.parse_catalog({}, dict(index, format=plan.FORMAT + 1))
  requests = [{"source": repo.source, "id": "test"}]
  previous = (repo.root / "state.json").read_bytes()
  revision = repo.state["revision"]
  def request(action, **data):
    return zg.manage(dict(action=action, requests=requests, revision=revision, **data), lambda: True, lambda: None,
                     repo.root, lambda url, *_: repo.data[url.split("/")[-1]])
  preview = request("plan")
  assert [row["id"] for row in preview["packages"]] == ["vehicle", "test"]
  assert (repo.root / "state.json").read_bytes() == previous
  approvals = [{"trust": "github.com/example/ZeroG@" + "1"*40 + "#" + row["id"]} for row in preview["packages"]]
  with pytest.raises(zg.Invalid, match="Review"):
    request("apply", signature="fake", approvals=approvals)
  with pytest.raises(zg.Invalid, match="trust"):
    request("apply", signature=preview["signature"], approvals=approvals[::-1])
  theme = repo.data["theme.json"]
  repo.data["theme.json"] = b"wrong"
  with pytest.raises(zg.Invalid, match="integrity"):
    request("apply", signature=preview["signature"], approvals=approvals)
  assert (repo.root / "state.json").read_bytes() == previous
  repo.data["theme.json"] = theme
  result = request("apply", signature=preview["signature"], approvals=approvals)
  assert [p["id"] for p in result["installed"]] == ["vehicle", "test"]
  assert len(list(zg.history.entries(repo.root))) == 1
  with pytest.raises(zg.Invalid, match="changed"):
    request("apply", signature=preview["signature"], approvals=approvals)


def test_profile_and_private_settings(tmp_path):
  item = module(["python", "network"], service={"events": ["tick"]})
  item["settings"] = [{"id": "url", "type": "secret", "default": "", "label": "Webhook"},
                      {"id": "label", "type": "text", "default": "OK", "label": "Name"}]
  pkg = package(item, {"extension/service.py": b"def handle(event, data, context): pass"})
  (tmp_path/"state.json").write_bytes(zg.encode({"installed": [pkg], "sources": [], "active": {}}))
  def page(action="", local=True, **kwargs):
    revision = zg.manage(None, lambda: True, lambda: None, tmp_path)["revision"]
    return zg.manage(dict(action=action, revision=revision, **kwargs) if action else None, lambda: True, lambda: None, tmp_path, local=local)
  fields = {"source": "test", "id": "test", "key": "url", "value": "private-field"}
  with pytest.raises(zg.Invalid):
    page("secret", local=False, **fields)
  with pytest.raises(zg.Invalid):
    page("setting", **fields)
  result = page("secret", **fields)
  assert result["installed"][0]["configured"] == ["url"]
  assert "private-field" not in json.dumps(result)
  ctx = services.Context(tmp_path, tmp_path, pkg, [pkg])
  assert ctx.secret("url") == "private-field"
  assert services.Context(tmp_path, tmp_path, dict(pkg, manifest="a"*64), [pkg]).secret("url") == "private-field"
  for other in (dict(pkg, source="other"), dict(pkg, id="other")):
    assert services.Context(tmp_path, tmp_path, other, [other]).secret("url") is None
  with pytest.raises(KeyError):
    ctx.secret("label")
  assert "private-field" not in (tmp_path / "state.json").read_text()
  page("checkpoint", name="Work")
  for _ in range(7):
    page("checkpoint")
  assert len(page()["history"]) == 6
  named, = list(zg.history.entries(tmp_path, named=True))
  assert b"private-field" not in named[0].read_bytes()
  page("clearHistory")
  assert page()["history"][0]["name"] == "Work"
  page("forgetProfile", key=named[0].stem)
  assert not page()["history"]
  # An old file left behind must never override a replacement or reappear after clearing it.
  legacy = ext.secret_file(tmp_path, pkg, "url", legacy=True)
  legacy.write_text("obsolete")
  assert ctx.secret("url") == "private-field"
  page("secret", **dict(fields, value=""))
  assert not legacy.exists() and ctx.secret("url") is None


def test_private_setting_survives_reviewed_updates(repo, monkeypatch):
  item = module(["python", "network"], service={"events": ["tick"]})
  field = {"id": "url", "type": "secret", "default": "", "label": "Webhook"}
  item["settings"] = [field]
  package(item, {"extension/service.py": b"def handle(event, data, context): pass"})
  identity = {"source": repo.source, "id": item["id"]}
  def page(action="", **args):
    payload = dict(action=action, revision=page()["revision"], **args) if action else None
    return zg.manage(payload, lambda: True, lambda: None, repo.root, lambda url, *_: repo.data[url.split("/")[-1]], local=True)

  def stage(root, pkg, *args, **kwargs):
    pkg.update(slot=pkg["manifest"], builtFor="a"*40, platforms=[])

  def release(version):
    item.update(version=version, description=f"Description {version}")
    repo.data["zerog.json"] = zg.encode({"format": 12, "name": "Test", "modules": [item]})
    page("refresh", source=repo.source)
    manifest = zg.digest(zg.encode(item))
    return {"trust": "github.com/example/ZeroG@" + "1"*40 + "#test", "port": manifest, "extension": manifest, "experimental": True}

  monkeypatch.setattr(zg.native, "stage", stage)
  monkeypatch.setattr(zg.compat, "local_reader", lambda _: lambda *_: "a"*40)
  page("install", **identity, **release("1.0.0"))
  original, = zg.read_state(repo.root)["installed"]
  # Emulate the manifest-specific filename written by the previous release.
  legacy = repo.root / "private" / zg.digest(json.dumps([repo.source, "test", original["manifest"], "url"]).encode())
  legacy.parent.mkdir(mode=0o700)
  legacy.write_text("private-field")
  legacy.chmod(0o600)
  ctx = services.Context(repo.root, repo.root, original, [original])
  assert ctx.secret("url") == "private-field"
  assert page()["installed"][0]["configured"] == ["url"]

  approval = release("1.0.1")
  preview = page("plan", requests=[identity])
  with pytest.raises(zg.Invalid, match="trust"):
    page("apply", requests=[identity], signature=preview["signature"], approvals=[{}])
  assert legacy.is_file() and ctx.secret("url") == "private-field"
  result = page("apply", requests=[identity], signature=preview["signature"], approvals=[approval])
  assert result["installed"][0]["configured"] == ["url"]
  assert "private-field" not in json.dumps(result)
  stable = ext.secret_file(repo.root, original, "url")
  assert not legacy.exists() and stable.stat().st_mode & 0o777 == 0o600
  assert ctx.secret("url") == "private-field"
  page("install", **identity, **release("1.0.2"))
  updated, = zg.read_state(repo.root)["installed"]
  assert services.Context(repo.root, repo.root, updated, [updated]).secret("url") == "private-field"
  assert "private-field" not in (repo.root / "state.json").read_text()
  assert all("private-field" not in path.read_text() for path, _ in zg.history.entries(repo.root))
  previous = page()["history"][0]["key"]
  page("secret", **identity, key="url", value="replacement")
  restored = page("restore", key=previous, authorize=previous)
  assert restored["installed"][0]["version"] == "1.0.1"
  assert ctx.secret("url") == "replacement"
  page("uninstall", **identity)
  assert not stable.exists() and ctx.secret("url") is None


def test_private_settings_reject_links_and_forget_retired_keys(tmp_path):
  item = module(["python"], service={"events": ["tick"]})
  item["settings"] = [{"id": "old", "type": "secret", "default": "", "label": "Old"}]
  pkg = package(item, {"extension/service.py": b"def handle(event, data, context): pass"})
  path = ext.secret_file(tmp_path, pkg, "old")
  path.parent.mkdir()
  outside = tmp_path / "outside"
  outside.write_text("unrelated")
  path.symlink_to(outside)
  assert services.Context(tmp_path, tmp_path, pkg, [pkg]).secret("old") is None
  path.unlink()
  field, = pkg["settings"]
  for changed in (dict(field, id="new"), dict(field, type="text")):
    path.write_text("private-field")
    current = dict(pkg, settings=[changed])
    zg.clean(tmp_path, {"sources": [], "installed": [current]})
    assert not path.exists()
    assert "private-field" not in json.dumps(zg.module_values(current, pkg))


def test_can_filters_and_messages(tmp_path, monkeypatch):
  from openpilot.cereal import messaging
  cfg = {"events": ["can", "message"], "can": [[0, 100]], "publish": ["speed"], "subscribe": ["data/speed"]}
  item = module(["python", "can", "messages"], service=cfg)
  pkg = package(item, {"extension/service.py": b"def handle(event, data, context): pass"})
  ctx = services.Context(tmp_path, tmp_path, pkg, [pkg])
  ctx.emit("speed", {"value": 2})
  with pytest.raises(ValueError):
    ctx.emit("other", {})
  service = services.Service(pkg, tmp_path, tmp_path)
  service.outbox = ctx.outbox
  assert services.sample_messages([service]) == {("test", "test/speed"): {"value": 2}}
  assert not service.outbox
  def frame(bus, address):
    return SimpleNamespace(src=bus, address=address, dat=b"abc")
  packet = SimpleNamespace(logMonoTime=123, valid=True, can=[frame(0, 100), frame(128, 100), frame(1, 100), frame(0, 101)])
  monkeypatch.setattr(messaging, "recv_one_or_none", Mock(side_effect=[packet, None, packet, None]))
  seen = services.can_sample(None, service.filters, 130)
  assert set(seen) == {(0, 100)}
  assert not services.can_sample(None, service.filters, 400_000_000)
  service.child, service.link = Mock(), Mock()
  service.send({"can": seen, "message": {("test","data/speed"): {"value": 2}, ("other","data/speed"): {"value": 4}}}, True, 1)
  result = json.loads(service.link.send.call_args.args[0])
  assert result["can"]["frames"][0]["data"] == "616263"
  assert result["message"] == {"data/speed": {"value": 2}}
  for filters in ([[128, 100]], [[0, 100]] * 2, [[0, -1]], []):
    with pytest.raises(ValueError):
      ext.validate(module(["python", "can", "messages"], service=dict(cfg, can=filters)), ["extension/service.py"])
