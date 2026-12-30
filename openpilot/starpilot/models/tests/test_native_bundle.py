import hashlib
import os
from pathlib import Path

import pytest

from openpilot.common.file_chunker import get_existing_chunks
from openpilot.starpilot.models import jetlink_adapter, laboratory, manager
from openpilot.starpilot.models.runtime_bridge import native


def test_bundled_graph_identity():
  graphs = Path(native.__file__).parent / "graphs"
  assert set(native.ARTIFACTS) == {"scarab", "dm", "road-1928", "road-1344", "dm-1928", "dm-1344"}
  for name, (role, expected) in native.ARTIFACTS.items():
    assert role == ("monitoring" if name.startswith("dm") else "driving")
    path = graphs / f"{name}.pkl"
    entries = get_existing_chunks(path)
    digest = hashlib.sha256()
    for part in entries if entries == [path] else entries[1:]:
      assert not part.is_symlink()
      digest.update(part.read_bytes())
    assert digest.hexdigest() == expected


@pytest.mark.parametrize("other", ["small", "big", "randomizer", "laboratory", "jetlink", "download", None])
def test_native_only_for_bundled_small(tmp_path, monkeypatch, other):
  prefs = {"small": "other" if other == "small" else manager.DEFAULT_SMALL,
           "big": "other" if other == "big" else "", "randomizer": other == "randomizer"}
  monkeypatch.setattr(manager, "preferences", lambda root: prefs)
  monkeypatch.setattr(jetlink_adapter, "link_on", lambda: other == "jetlink")
  monkeypatch.setattr(laboratory, "configuration", lambda root: {"enabled": other == "laboratory"})
  if other == "download":
    cached = manager.artifact_path(manager.DEFAULT_SMALL, tmp_path)
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"old ch3 download")
  from openpilot.common import hardware

  monkeypatch.setattr(hardware, "AGNOS", True)
  monkeypatch.setattr(hardware.HARDWARE, "get_device_type", lambda: "mici")
  monkeypatch.setattr(manager, "ROOT", tmp_path)
  monkeypatch.setenv("QCOM_PRIORITY", "12")
  calls = []
  monkeypatch.setattr(native.runtime, "selected_legacy", lambda: False)
  monkeypatch.setattr(native.runtime, "prepare", lambda role: calls.append(("legacy", role)))
  monkeypatch.setattr(native, "activate", lambda role: calls.append(("native", role)))
  bundled = other in (None, "download")
  assert native.prepare("driving") == bundled
  assert calls == [("native" if bundled else "legacy", "driving")]
  assert os.environ["QCOM_PRIORITY"] == ("12" if bundled else "8")


def test_inventory_rejects_link(tmp_path):
  package = tmp_path / "tinygrad"
  package.mkdir()
  source = package / "__init__.py"
  source.write_text("original")
  digest = native.source_hash(tmp_path)
  source.write_text("changed")
  assert native.source_hash(tmp_path) != digest
  (package / "shadow.py").symlink_to(source)
  with pytest.raises(ValueError, match="Symlink"):
    native.source_hash(tmp_path)


@pytest.mark.parametrize("other", ["big", "randomizer", "laboratory", "jetlink", None])
def test_small_nav_runs_natively_alone(tmp_path, monkeypatch, other):
  prefs = {"small": "small-nav", "big": "other" if other == "big" else "", "randomizer": other == "randomizer"}
  monkeypatch.setattr(manager, "preferences", lambda root: prefs)
  monkeypatch.setattr(jetlink_adapter, "link_on", lambda: other == "jetlink")
  monkeypatch.setattr(laboratory, "configuration", lambda root: {"enabled": other == "laboratory"})
  assert native.native_driving(tmp_path) == (None if other else "small-nav")


@pytest.mark.parametrize("saved,graph", [("small-nav", "small-nav"), (manager.DEFAULT_SMALL, "scarab")])
def test_driving_starts_the_pinned_graph(tmp_path, monkeypatch, saved, graph):
  from openpilot.common import hardware

  monkeypatch.setattr(hardware, "AGNOS", True)
  monkeypatch.setattr(manager, "ROOT", tmp_path)
  monkeypatch.setattr(manager, "preferences", lambda root: {"small": saved, "big": "", "randomizer": False})
  monkeypatch.setattr(jetlink_adapter, "link_on", lambda: False)
  monkeypatch.setattr(laboratory, "configuration", lambda root: {"enabled": False})
  monkeypatch.setattr(native, "_driving", "scarab")
  monkeypatch.setattr(native, "_download", None)
  monkeypatch.setattr(native.runtime, "selected_legacy", lambda: False)
  calls = []
  monkeypatch.setattr(native, "activate", calls.append)
  assert native.prepare("driving") and calls == ["driving"]
  assert (native.selected_driving(), native.selected_download()) == (graph, None)


def test_small_nav_catalog_row_is_pinned():
  row = manager.catalog(Path("/nonexistent"))["small-nav"]
  assert row["artifact_sha256"] == native.DOWNLOADED["small-nav"] and row["artifact_format"] == manager.NATIVE_ABI
  for change in ({"artifact_sha256": "0" * 64}, {"id": "other"}, {"version": "v15"}):
    with pytest.raises(manager.ModelError):
      manager.validate_manifest({**manager.read_json(manager.CATALOG_PATH), "models": [{**row, **change}]})


def test_native_graph_never_reaches_the_other_runtime(tmp_path, monkeypatch):
  prefs = {**manager.preferences(tmp_path), "small": "small-nav"}
  monkeypatch.setattr(manager, "preferences", lambda root: prefs)
  monkeypatch.setattr(manager, "verified_artifact", lambda mid, *_: tmp_path / mid)
  monkeypatch.setattr(manager, "shipped_default", lambda: tmp_path / "shipped")
  chosen = manager.resolve_runtime(False, root=tmp_path)
  assert (chosen.small_id, chosen.small_path) == (manager.DEFAULT_SMALL, tmp_path / "shipped")
  offered = []
  prefs["randomizer"] = True
  manager.randomize_next_start(False, root=tmp_path, chooser=lambda ids: offered.extend(ids) or ids[0])
  assert offered and "small-nav" not in offered


@pytest.mark.parametrize("device,small,big,randomizer,legacy", [
  ("tizi", "chronos-1-1", "", False, True),
  ("mici", "chronos-1-1", "", False, False),
  ("tizi", "chronos-1-1", "big", False, False),
  ("tizi", "chronos-1-1", "", True, False),
  ("tizi", manager.DEFAULT_SMALL, "", False, False),
])
def test_chronos_monitoring_runtime(monkeypatch, device, small, big, randomizer, legacy):
  from openpilot.common import hardware

  calls = []
  monkeypatch.setattr(hardware, "AGNOS", True)
  monkeypatch.setattr(hardware.HARDWARE, "get_device_type", lambda: device)
  monkeypatch.setattr(manager, "preferences", lambda: {"small": small, "big": big, "randomizer": randomizer})
  monkeypatch.setattr(native.runtime, "selected_legacy", lambda: False)
  monkeypatch.setattr(native.runtime, "prepare", lambda role: calls.append(("legacy", role)))
  monkeypatch.setattr(native, "activate", lambda role: calls.append(("native", role)))
  assert native.prepare("monitoring") == (not legacy)
  assert calls == [("legacy" if legacy else "native", "monitoring")]


@pytest.mark.parametrize("device,model,priority,expected", [
  ("mici", "spz_polaris_vega", "12", "8"),
  ("tizi", "spz_polaris_vega2", "12", "8"),
  ("tici", "spz_polaris_vega", "12", "8"),
  ("mici", "spz_polaris_vega", "4", "4"),
  ("tizi", "chronos-1-1", "12", "12"),
])
def test_catalog_priority_before_gpu_setup(monkeypatch, device, model, priority, expected):
  from openpilot.common import hardware

  monkeypatch.setattr(hardware, "AGNOS", True)
  monkeypatch.setattr(hardware.HARDWARE, "get_device_type", lambda: device)
  monkeypatch.setattr(manager, "preferences", lambda root: {"small": model, "big": "", "randomizer": False})
  monkeypatch.setattr(jetlink_adapter, "link_on", lambda: False)
  monkeypatch.setattr(laboratory, "configuration", lambda root: {"enabled": False})
  monkeypatch.setenv("QCOM_PRIORITY", priority)
  monkeypatch.setattr(native.runtime, "selected_legacy", lambda: False)
  calls = []
  monkeypatch.setattr(native.runtime, "prepare", lambda role: calls.append((role, os.environ["QCOM_PRIORITY"])))
  assert not native.prepare("driving")
  assert calls == [("driving", expected)]
