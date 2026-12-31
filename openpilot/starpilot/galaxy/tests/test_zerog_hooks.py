import importlib
import json
import sys
from unittest.mock import Mock

import pytest

from openpilot.starpilot.galaxy import zerog as zg
from openpilot.starpilot.software import zerog_hooks as hooks
from openpilot.starpilot.zerog import request_safe_mode

SOURCE = {"host": "github", "project": "local/ZeroG", "commit": "a" * 40, "branch": "main"}
TARGET = "openpilot.panel:Widget.draw"
CODE = b"""def decorate(next_call, settings, *args, **kwargs):
  return settings["prefix"] + next_call(*args, **kwargs)
"""
PANEL = b"""def draw(x):
  return x

class Widget:
  def draw(self, x):
    return x

  @staticmethod
  def label(x):
    return x

  @classmethod
  def title(cls):
    return cls.__name__
"""


def package(key="first"):
  return {"id": key, "name": key, "author": "Test", "version": "1.0.0", "description": "Test", "experimental": True,
          "port": {"hooks": 1, "targets": {TARGET: "decorate"}, "platforms": [], "dashcam": False, "firmware": {}},
          "files": [{"path": "hooks.py", "size": len(CODE), "sha256": zg.digest(CODE)}]}


def test_consent():
  index = {"format": 8, "name": "Test", "modules": [package()]}
  item = zg.read_catalog(SOURCE.copy(), index, None)["packages"][0]
  assert item["kind"] == "Port" and not item["base"] and TARGET in item["changes"]
  assert zg.package(SOURCE, dict(package(), experimental=False))["experimental"] is False
  with pytest.raises(zg.Invalid, match="format 8"):
    zg.read_catalog(SOURCE.copy(), dict(index, format=7), None)
  consent = {"experimental": True, "port": item["manifest"], "hooks": item["manifest"]}
  zg.confirm_release(consent, item, True)
  with pytest.raises(zg.Invalid, match="direct local"):
    zg.confirm_release(consent, item, False)
  with pytest.raises(zg.Invalid, match="runtime hooks"):
    zg.confirm_release(dict(consent, hooks="0" * 64), item, True)
  for change in [{"hooks": True}, {"firmware": {"panda": "a" * 64}}, {"targets": {}}, {"system": True}, {"platforms": ["TEST"]}]:
    with pytest.raises(zg.Invalid):
      zg.package(SOURCE, dict(package(), port=dict(item["port"], **change)))
  for change in [{"base": "a" * 40}, {"experimental": "false"}, {"files": [dict(item["files"][0], path="other.py")]}]:
    with pytest.raises(zg.Invalid):
      zg.package(SOURCE, dict(package(), **change))


@pytest.mark.parametrize("target", ["sys:exit", "openpilot..file:foo", "openpilot.test:__init__", "openpilot.system.manager.manager:main",
                                    "openpilot.selfdrive.pandad.pandad:main", "openpilot.starpilot.software.zerog_native:activate",
                                    "openpilot.system.updated.updated:main", "openpilot.starpilot.galaxy.zerog:manage"])
def test_reserved(target):
  with pytest.raises(ValueError):
    hooks.source_path(target)


def test_preflight():
  assert hooks.source_path("opendbc.car.testcar.interface:CarInterface.update") == "opendbc_repo/opendbc/car/testcar/interface.py"
  hooks.check({TARGET: "decorate"}, CODE, lambda path: PANEL)
  with pytest.raises(ValueError, match="Widget.draw"):
    hooks.check({TARGET: "decorate"}, CODE, lambda path: PANEL.replace(b"def draw", b"def missing"))
  with pytest.raises(ValueError, match="next_call"):
    hooks.check({TARGET: "decorate"}, b"def decorate(x): pass", lambda path: PANEL)
  with pytest.raises(ValueError, match="decorate"):
    hooks.check({TARGET: "decorate"}, CODE.replace(b"def ", b"async def "), lambda path: PANEL)


@pytest.mark.parametrize("calls", [0, 1, 2])
def test_wrapper_fails_without_duplicate_calls(calls):
  callback = Mock()
  def broken(next_call, settings, *args, **kwargs):
    callback()
    for _ in range(calls):
      next_call(*args, **kwargs)
    raise RuntimeError
  original = Mock(return_value=13)
  wrapped = hooks.wrap(original, broken, {}, "test")
  assert wrapped(1) == 13
  original.assert_called_once_with(1)
  assert wrapped(2) == 13
  callback.assert_called_once()
  assert original.call_count == 2


def test_speed_observer_only_records_extra_limits_without_affecting_call_chain(monkeypatch):
  from openpilot.common.swaglog import cloudlog
  emit = Mock()
  monkeypatch.setattr(cloudlog, "event", emit)
  ctx = {"daemon": "navmapd"}
  monkeypatch.setattr(cloudlog, "get_ctx", lambda: ctx)
  monkeypatch.setattr("time.monotonic_ns", lambda: 1)
  inner = Mock(return_value=None)
  limit = Mock(side_effect=lambda call, settings, *args, **kwargs: min(8., call(*args, **kwargs) or 10.))
  wrapped = hooks.wrap(inner, limit, {}, "one", observe=hooks.speed_observer("a" * 64))
  assert wrapped(None, None, 1, 10.) == 8.
  emit.assert_not_called()
  ctx["daemon"] = "plannerd"
  assert wrapped(None, None, 1, 10.) == 8.
  assert wrapped(cruise_mps=10.) == 8.
  emit.assert_called_once_with("zerog.speed.v1", manifest="a" * 64, beforeMps=10., limitMps=8.)
  monkeypatch.setattr("time.monotonic_ns", lambda: 1_000_000_001)
  inner.return_value = 7.
  assert wrapped(cruise_mps=10.) == 7.
  assert emit.call_count == 1
  inner.return_value = 9.
  emit.side_effect = OSError()
  assert wrapped(cruise_mps=10.) == 8.
  assert inner.call_count == limit.call_count == 5
  emit.assert_called_with("zerog.speed.v1", manifest="a" * 64, beforeMps=9., limitMps=8.)


def test_original_fault_cannot_be_hidden():
  def suppress(next_call, settings):
    try:
      next_call()
    except ValueError:
      return 0
  original = Mock(side_effect=ValueError("original"))
  with pytest.raises(ValueError, match="original"):
    hooks.wrap(original, suppress, {}, "test")()
  original.assert_called_once()


def test_chain_and_safe_mode(tmp_path, monkeypatch):
  import openpilot
  slot = "a" * 64
  folder = tmp_path / "ports" / slot
  (folder / hooks.DIRECTORY).mkdir(parents=True)
  path = tmp_path / "openpilot"
  path.mkdir()
  (path / "panel.py").write_bytes(PANEL)
  monkeypatch.setattr(openpilot, "__path__", [str(path), *openpilot.__path__])
  monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
  packages = []
  for key in ("first", "second"):
    raw = package(key)
    for attr in ("draw", "Widget.title", "Widget.label"):
      raw["port"]["targets"]["openpilot.panel:" + attr] = "decorate"
    p = zg.package(SOURCE, raw)
    packages.append(dict(p, consent=p["manifest"], source="local", enabled=True, slot=slot, settingValues={"prefix": key}))
    (folder / hooks.location(p["manifest"])).write_bytes(CODE)
  state = tmp_path / "state.json"
  state.write_text(json.dumps({"sources": [], "installed": packages, "active": {}}))
  (folder / hooks.DIRECTORY / "index.json").write_text(json.dumps([hooks.plan(p) for p in packages]))
  try:
    hooks.install(slot, tmp_path)
    panel = importlib.import_module("openpilot.panel")
    assert panel.Widget().draw(x="!") == panel.draw("!") == panel.Widget.label("!") == "secondfirst!"
    assert panel.Widget.title() == "secondfirstWidget"
    sys.meta_path.pop(0)
    sys.modules.pop("openpilot.panel")
    request_safe_mode(tmp_path)
    hooks.install(slot, tmp_path)
    assert importlib.import_module("openpilot.panel").Widget.title() == "Widget"
  finally:
    for p in packages:
      sys.modules.pop("zerog_" + p["manifest"], None)
    sys.modules.pop("openpilot.panel", None)
    vars(openpilot).pop("panel", None)
    hooks.load.cache_clear()


ADVANCED = PANEL + b"""
  @property
  def color(self):
    return self.value

  @color.setter
  def color(self, color):
    self.value = color

  async def fetch(self, x):
    return x
"""
HANDLERS = CODE + b"""
def save(next_call, settings, *args, **kwargs):
  return next_call(args[0], args[1].lower())

async def fetch(next_call, settings, *args, **kwargs):
  return settings["prefix"] + await next_call(*args, **kwargs)
"""
TARGETS = {"openpilot.panel:Widget.color@get": "decorate", "openpilot.panel:Widget.color@set": "save",
           "openpilot.panel:Widget.fetch@async": "fetch", "openpilot.panel:missing": {"handler": "decorate", "optional": True}}


def test_v2_preflight():
  raw = package()
  rule = raw["port"]
  rule.update(hooks=2, targets=TARGETS)
  with pytest.raises(zg.Invalid, match="format 9"):
    zg.read_catalog(SOURCE.copy(), {"format": 8, "name": "Test", "modules": [raw]}, None)
  zg.read_catalog(SOURCE.copy(), {"format": 9, "name": "Test", "modules": [raw]}, None)
  assert hooks.check(TARGETS, HANDLERS, lambda _: ADVANCED) == ["openpilot.panel:missing"]
  with pytest.raises(ValueError, match="None of"):
    hooks.check({"openpilot.panel:missing": {"handler": "decorate", "optional": True}}, CODE, lambda _: PANEL)
  with pytest.raises(ValueError, match="fetch"):
    hooks.check(TARGETS, HANDLERS, lambda _: ADVANCED.replace(b"async def", b"def"))
  with pytest.raises(ValueError, match="save"):
    hooks.check(TARGETS, HANDLERS.replace(b"def save", b"async def save"), lambda _: ADVANCED)
  with pytest.raises(ValueError, match="Protected"):
    hooks.check({"openpilot.system.manager.manager:main": {"handler": "decorate", "optional": True}}, CODE, lambda _: PANEL)
  with pytest.raises(ValueError, match="declaration"):
    hooks.validate(dict(rule, hooks=1), ["hooks.py"])
  for bad in ({"priority": 101}, {"priority": False}, {"optional": 1}, {"when": "missing"}, {"unknown": 1}):
    with pytest.raises(ValueError, match="declaration"):
      hooks.validate(dict(rule, targets={TARGET: {"handler": "decorate", **bad}}), ["hooks.py"])


def test_property_async_priority_and_toggle(tmp_path, monkeypatch):
  import asyncio
  import openpilot
  slot = "b" * 64
  directory = tmp_path / "ports" / slot / hooks.DIRECTORY
  directory.mkdir(parents=True)
  path = tmp_path / "openpilot"
  path.mkdir()
  (path / "panel.py").write_bytes(ADVANCED)
  monkeypatch.setattr(openpilot, "__path__", [str(path), *openpilot.__path__])
  monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
  items = []
  for key, priority in (("first", 1), ("second", -1)):
    raw = package(key)
    raw["settings"] = [{"id": "visible", "type": "toggle", "default": True, "label": "Visible"}]
    targets = {**TARGETS, TARGET: {"handler": "decorate", "priority": priority},
               "openpilot.panel:draw": {"handler": "decorate", "when": "visible"}}
    raw["port"].update(hooks=2, targets=targets)
    raw["files"][0].update(sha256=zg.digest(HANDLERS), size=len(HANDLERS))
    p = zg.package(SOURCE, raw)
    values = {"prefix": key, "visible": key == "first"}
    with pytest.raises(ValueError, match="optional"):
      hooks.plan(dict(p, skippedHooks=[TARGET]))
    skipped = hooks.check(targets, HANDLERS, lambda _: ADVANCED)
    items.append(dict(p, consent=p["manifest"], source="local", enabled=True, slot=slot, settingValues=values, skippedHooks=skipped))
    assert "openpilot.panel:missing" not in hooks.plan(items[-1])[2]
    (directory / (p["manifest"] + ".py")).write_bytes(HANDLERS)
  (tmp_path / "state.json").write_text(json.dumps({"sources": [], "installed": items, "active": {}}))
  (directory / "index.json").write_text(json.dumps([hooks.plan(p) for p in items]))
  try:
    hooks.install(slot, tmp_path)
    panel = importlib.import_module("openpilot.panel")
    widget = panel.Widget()
    widget.color = "GREEN"
    assert widget.color == "secondfirstgreen"
    assert asyncio.run(widget.fetch("!")) == "secondfirst!"
    assert widget.draw("!") == "firstsecond!"
    assert panel.draw("!") == "first!"
  finally:
    for p in items:
      sys.modules.pop("zerog_" + p["manifest"], None)
    sys.modules.pop("openpilot.panel", None)
    vars(openpilot).pop("panel", None)
    hooks.load.cache_clear()


def test_async_failures_and_cancellation():
  import asyncio
  from unittest.mock import AsyncMock

  async def broken(next_call, settings):
    await next_call()
    await next_call()

  async def suppress(next_call, settings):
    try:
      await next_call()
    except (ValueError, asyncio.CancelledError):
      return False

  original = AsyncMock(return_value=42)
  assert asyncio.run(hooks.wrap_async(original, broken, {}, "test")()) == 42
  original.assert_awaited_once()
  for error in (ValueError, asyncio.CancelledError):
    original = AsyncMock(side_effect=error)
    with pytest.raises(error):
      asyncio.run(hooks.wrap_async(original, suppress, {}, "test")())
    original.assert_awaited_once()


def test_slow_controller_is_charged_only_for_its_own_work(monkeypatch, caplog):
  from openpilot.starpilot.software import zerog_dispatch
  budget = hooks.control_budget("openpilot.selfdrive.controls.lib.longcontrol", "LongControl.update")
  assert budget == 10_000_000
  assert hooks.control_budget("openpilot.selfdrive.controls.lib.lateral_controller_factory", "create_lateral_controller") == 0
  assert hooks.control_budget("openpilot.selfdrive.ui.panel", "Panel.update") == 0
  now = 0
  monkeypatch.setattr(zerog_dispatch, "monotonic_ns", lambda: now)
  calls = []

  def original(value):
    nonlocal now
    calls.append("original")
    now += 5 * budget
    return value

  def slow(next_call, settings, value):
    nonlocal now
    calls.append("slow")
    now += budget if value != 2 else 1
    return next_call(value) + 1

  def fast(next_call, settings, value):
    calls.append("fast")
    return next_call(value)

  inner = hooks.wrap(original, slow, {}, "inner", budget_ns=budget)
  chain = hooks.wrap(inner, fast, {}, "outer", budget_ns=budget)
  assert [chain(i) for i in range(12)] == list(range(1, 13))
  assert calls.count("original") == calls.count("fast") == calls.count("slow") == 12
  assert caplog.text.count("Slow ZeroG hook inner") == 1
  assert "outer" not in caplog.text


def test_hook_without_deadline_does_not_read_a_clock(monkeypatch):
  from openpilot.starpilot.software import zerog_dispatch
  clock = Mock(side_effect=AssertionError("unexpected clock read"))
  monkeypatch.setattr(zerog_dispatch, "monotonic_ns", clock)
  wrapped = hooks.wrap(lambda x: x, lambda call, settings, x: call(x) + 1, {}, "panel")
  assert wrapped(2) == 3
  clock.assert_not_called()
