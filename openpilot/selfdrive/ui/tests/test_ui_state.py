"""The car view's read-only settings keep values until their files change."""

from openpilot.selfdrive.ui.ui_state import ProjectionParams
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.param_changes import EVERYTHING


class Source:
  def __init__(self):
    self.values, self.reads = {"IsMetric": True, "Speed": 3}, 0

  def get_bool(self, key, block=False):
    self.reads += 1
    return self.values[key]

  def get(self, key, block=False, return_default=False):
    self.reads += 1
    return self.values[key]

  def get_param_path(self, key=""):
    return getattr(self, "directory", "/nonexistent") + "/" + key


class Changes:
  def __init__(self):
    self.pending: set | None = set()

  def changed(self):
    pending, self.pending = self.pending, set()
    return pending

  def close(self):
    pass


def params_with_changes():
  source, changes = Source(), Changes()
  params = ProjectionParams(source)  # ty: ignore[invalid-argument-type]
  params._changes = changes  # ty: ignore[invalid-assignment]
  return params, source, changes


def test_values_are_read_once_until_their_key_changes():
  params, source, changes = params_with_changes()
  assert params.get_bool("IsMetric") and params.get_bool("IsMetric") and params.get("Speed") == 3
  assert source.reads == 2
  source.values["IsMetric"] = False
  assert params.get_bool("IsMetric")
  changes.pending = {"IsMetric"}
  assert not params.get_bool("IsMetric") and params.get("Speed") == 3
  assert source.reads == 3


def test_lost_events_turn_the_cache_off():
  params, source, changes = params_with_changes()
  params.get("Speed")
  changes.pending = EVERYTHING
  source.values["Speed"] = 4
  assert params.get("Speed") == 4 and params.get("Speed") == 4
  assert source.reads == 3 and params._changes is None


def test_blocking_reads_and_unwatched_directories_go_to_the_source():
  params, source, _ = params_with_changes()
  params.get("Speed", block=True)
  params.get("Speed", True)
  assert source.reads == 2
  assert ProjectionParams(Source())._changes is None  # ty: ignore[invalid-argument-type]


def saved_params(tmp_path):
  params, source, changes = params_with_changes()
  source.directory = str(tmp_path)
  return params, changes


def test_saved_reads_are_kept_until_their_file_changes(tmp_path):
  params, changes = saved_params(tmp_path)
  (tmp_path / "Mask").write_bytes(b"1")
  assert read_saved(params, "Mask", 8) == (b"1", True)
  (tmp_path / "Mask").write_bytes(b"22")
  assert read_saved(params, "Mask", 8) == (b"1", True)
  changes.pending = {"Mask"}
  assert read_saved(params, "Mask", 8) == (b"22", True)
  (tmp_path / "Mask").unlink()
  changes.pending = {"Mask"}
  assert read_saved(params, "Mask", 8) == (None, True)


def test_unreadable_saved_reads_are_not_kept(tmp_path):
  params, _ = saved_params(tmp_path)
  (tmp_path / "Mask").write_bytes(b"too long")
  assert read_saved(params, "Mask", 2) == (b"", False)
  (tmp_path / "Mask").write_bytes(b"ok")
  assert read_saved(params, "Mask", 2) == (b"ok", True)


def test_saved_reads_go_to_the_file_once_events_are_lost(tmp_path):
  params, changes = saved_params(tmp_path)
  (tmp_path / "Mask").write_bytes(b"1")
  assert read_saved(params, "Mask", 8) == (b"1", True)
  changes.pending = EVERYTHING
  (tmp_path / "Mask").write_bytes(b"2")
  assert read_saved(params, "Mask", 8) == (b"2", True)
  assert params._changes is None and not params._saved
