"""Test the car-screen stream lease."""
import os
from unittest.mock import Mock

from openpilot.starpilot.system.starport import projection_stream_lease
from openpilot.starpilot.system.starport.projection_map_lease import MAX_AGE_S, lease_is_fresh
from openpilot.starpilot.system.starport.projection_stream_lease import StreamLeaseReader, StreamLeaseWriter


def test_lease_is_active_only_while_fresh_and_ends_on_release(tmp_path):
  path = str(tmp_path / 'lease')
  writer = StreamLeaseWriter(path)
  assert not lease_is_fresh(path)
  writer.touch(now=100.0)
  mtime = os.stat(path).st_mtime
  assert lease_is_fresh(path, now=mtime)
  assert lease_is_fresh(path, now=mtime + MAX_AGE_S)
  assert not lease_is_fresh(path, now=mtime + MAX_AGE_S + 0.5)
  assert not lease_is_fresh(path, now=mtime - 1.0)
  writer.release()
  assert not lease_is_fresh(path)
  writer.release()


def test_reader_stats_at_most_once_a_second(tmp_path):
  path = str(tmp_path / 'lease')
  clock = [10.0]
  reader = StreamLeaseReader(path, clock=lambda: clock[0])
  assert reader() is False
  StreamLeaseWriter(path).touch()
  clock[0] = 10.9
  assert reader() is False, 'cached'
  clock[0] = 11.0
  assert reader() is True
  os.unlink(path)
  clock[0] = 11.5
  assert reader() is True
  clock[0] = 12.0
  assert reader() is False
  StreamLeaseWriter(path).touch()
  clock[0] = 5.0
  assert reader() is True, 'a clock that went back reads again'


def test_reader_recovers_after_a_lease_read_error(monkeypatch):
  clock = [0.0]
  reader = StreamLeaseReader(clock=lambda: clock[0])
  failed = PermissionError()
  read = Mock(side_effect=[True, failed, failed, True, failed])
  report = Mock()
  monkeypatch.setattr(projection_stream_lease, 'lease_is_fresh', read)
  monkeypatch.setattr(projection_stream_lease.cloudlog, 'exception', report)
  for now, expected in enumerate((True, False, False, True, False)):
    clock[0] = float(now)
    assert reader() is expected
  assert report.call_count == 2


def test_lease_does_not_follow_symlinks(tmp_path, monkeypatch):
  target = tmp_path / 'target'
  target.touch()
  original_mtime = target.stat().st_mtime_ns
  path = tmp_path / 'lease'
  path.symlink_to(target)
  report = Mock()
  monkeypatch.setattr(projection_stream_lease.cloudlog, 'exception', report)
  writer = StreamLeaseWriter(str(path))
  writer.touch(now=100.0)
  writer.touch(now=101.0)
  assert not lease_is_fresh(str(path))
  assert target.stat().st_mtime_ns == original_mtime
  report.assert_called_once()
