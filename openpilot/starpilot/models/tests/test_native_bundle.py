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
  monkeypatch.setattr(manager, "artifact_path", lambda mid, root: root / "model")
  monkeypatch.setattr(jetlink_adapter, "link_on", lambda: other == "jetlink")
  monkeypatch.setattr(laboratory, "configuration", lambda root: {"enabled": other == "laboratory"})
  if other == "download":
    (tmp_path / "model").touch()
  assert native.bundled_driving(tmp_path) == (other is None)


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
