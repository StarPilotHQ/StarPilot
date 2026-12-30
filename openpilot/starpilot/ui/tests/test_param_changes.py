"""The car view keeps saved settings until their files change."""

import sys

import pytest

from openpilot.starpilot.ui.param_changes import ParamChanges


@pytest.mark.skipif(sys.platform != "linux", reason="inotify is Linux only")
def test_changes_name_written_and_removed_keys(tmp_path):
  changes = ParamChanges(str(tmp_path))
  try:
    assert changes.changed() == set()
    (tmp_path / "IsMetric").write_text("1")
    (tmp_path / ".tmp").write_text("0")
    (tmp_path / ".tmp").rename(tmp_path / "AlwaysOnDM")
    assert {"IsMetric", "AlwaysOnDM"} <= changes.changed()  # ty: ignore[unsupported-operator]
    (tmp_path / "IsMetric").unlink()
    assert "IsMetric" in changes.changed()  # ty: ignore[unsupported-operator]
    assert changes.changed() == set()
  finally:
    changes.close()
