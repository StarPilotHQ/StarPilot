import hashlib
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
  assert native.bundled_driving(tmp_path) == (other in (None, "download"))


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
