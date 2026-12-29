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
  for change in [{"base": "a" * 40}, {"experimental": False}, {"files": [dict(item["files"][0], path="other.py")]}]:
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
