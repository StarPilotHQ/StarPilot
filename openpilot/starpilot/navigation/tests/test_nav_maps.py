import gzip
import hashlib
import io
import json
import sqlite3
import time
from contextlib import closing

import pytest

from openpilot.selfdrive.navigation.tests.test_navigation import road_tile
from openpilot.starpilot.navigation import nav_maps
from openpilot.starpilot.navigation.nav_maps import NavMapError, NavMapsOwner, installed, open_maps, validate_index


def map_file(path, tiles):
  with closing(sqlite3.connect(path)) as db:
    db.execute('CREATE TABLE t (z INTEGER, x INTEGER, y INTEGER, d BLOB, PRIMARY KEY (z, x, y)) WITHOUT ROWID')
    db.executemany('INSERT INTO t VALUES (15, ?, ?, ?)', tiles)
    db.commit()
  return path.read_bytes()


class Response(io.BytesIO):
  def __init__(self, data, status=200):
    super().__init__(data)
    self.status = status


class Host:
  def __init__(self, files):
    self.files, self.asked, self.cut, self.ranges = files, [], None, True

  def __call__(self, request, timeout):
    url = request if isinstance(request, str) else request.full_url
    start = 0 if isinstance(request, str) else int(request.headers.get('Range', 'bytes=0-')[6:-1])
    assert url.startswith(nav_maps.ORIGIN + '/')
    self.asked.append((url.rsplit('/', 1)[-1], start))
    data = self.files[url.rsplit('/', 1)[-1]]
    if not self.ranges:
      return Response(data)
    return Response(data[start:self.cut], 206 if start else 200)


@pytest.fixture
def setup(tmp_path, monkeypatch):
  monkeypatch.setattr(nav_maps, 'MIN_FREE_BYTES', 0)
  data = map_file(tmp_path / 'source.sqlite', [(5, 6, gzip.compress(road_tile())), (5, 7, b'')])
  digest = hashlib.sha256(data).hexdigest()
  row = {'id': 'ca-on', 'name': 'Ontario', 'country': 'Canada', 'size': len(data), 'sha256': digest}
  host = Host({'index.json': json.dumps({'version': 1, 'regions': [row]}).encode(), f'ca-on.{digest}.sqlite': data})
  state = {'parked': True}
  root = tmp_path / 'maps'
  owner = NavMapsOwner(parked=lambda: state['parked'], supported=lambda: True, root=root, opener=host)
  owner.snapshot()
  owner.index_thread.join()
  yield owner, host, state, root, row, data
  owner.close()


def finish(owner):
  owner.thread.join(timeout=10)
  return owner.snapshot()


def test_download_check_use_and_delete(setup, tmp_path):
  owner, _, _, root, row, data = setup
  assert [(r['id'], r['installed']) for r in owner.snapshot()['regions']] == [('ca-on', False)]
  assert open_maps(root, tmp_path / 'none') is None
  owner.action({'action': 'download', 'id': 'ca-on'})
  result = finish(owner)
  assert result['job']['state'] == 'complete' and result['regions'][0]['installed'] and not result['regions'][0]['update']
  assert installed(root)['ca-on']['path'].read_bytes() == data
  with closing(open_maps(root, tmp_path / 'none')) as archive:
    assert archive.get(15, 5, 6) == road_tile()
    assert archive.get(15, 5, 7) == b''
    assert archive.get(15, 9, 9) is None and archive.get(14, 5, 6) is None
  assert not owner.action({'action': 'delete', 'id': 'ca-on'})['regions'][0]['installed']
  assert not list(root.glob('*.sqlite'))


def test_an_interrupted_download_continues(setup):
  owner, host, _, root, row, data = setup
  host.cut = 1000
  owner.action({'action': 'download', 'id': 'ca-on'})
  assert finish(owner)['job']['state'] == 'failed'
  assert installed(root) == {}
  host.cut = None
  owner.action({'action': 'download', 'id': 'ca-on'})
  assert finish(owner)['job']['state'] == 'complete'
  assert host.asked[-1][1] == 1000


def test_a_host_without_ranges_starts_over(setup):
  owner, host, _, root, row, data = setup
  (root / f"ca-on.{row['sha256']}.part").write_bytes(b'x' * 100)
  host.ranges = False
  owner.action({'action': 'download', 'id': 'ca-on'})
  assert finish(owner)['job']['state'] == 'complete'
  assert installed(root)['ca-on']['path'].read_bytes() == data


def test_a_damaged_download_is_never_used(setup):
  owner, host, _, root, row, data = setup
  host.files[f"ca-on.{row['sha256']}.sqlite"] = data[:-1] + bytes([data[-1] ^ 1])
  owner.action({'action': 'download', 'id': 'ca-on'})
  assert finish(owner)['job']['state'] == 'failed'
  assert installed(root) == {} and not list(root.glob('*.part'))


def test_parked_only(setup):
  owner, _, state, root, _, _ = setup
  state['parked'] = False
  for action in ('download', 'delete'):
    with pytest.raises(NavMapError):
      owner.action({'action': action, 'id': 'ca-on'})
  state['parked'] = True
  calls = iter([True, False])
  owner.parked = lambda: next(calls, False)
  owner.action({'action': 'download', 'id': 'ca-on'})
  owner.thread.join(timeout=10)
  assert owner.job['state'] == 'cancelled' and installed(root) == {}


def test_a_new_map_replaces_the_old_one(setup):
  owner, _, _, root, row, _ = setup
  old = root / f"ca-on.{'0' * 64}.sqlite"
  old.write_bytes(b'old')
  assert owner.snapshot()['regions'][0]['update']
  owner.action({'action': 'download', 'id': 'ca-on'})
  finish(owner)
  assert not old.exists() and installed(root)['ca-on']['sha256'] == row['sha256']


def test_a_broken_file_does_not_hide_the_others(tmp_path):
  map_file(tmp_path / f"ca-on.{'1' * 64}.sqlite", [(5, 6, b'')])
  (tmp_path / f"us-mi.{'2' * 64}.sqlite").write_bytes(b'not a database')
  with closing(open_maps(tmp_path, tmp_path / 'none')) as archive:
    assert len(archive.maps) == 1 and archive.get(15, 5, 6) == b''


def test_a_damaged_tile_counts_as_missing(tmp_path):
  tile = gzip.compress(road_tile())
  map_file(tmp_path / f"ca-on.{'1' * 64}.sqlite", [(5, 6, tile[:12] + b'\xff' * 20 + tile[32:]), (5, 7, tile)])
  with closing(open_maps(tmp_path, tmp_path / 'none')) as archive:
    assert archive.get(15, 5, 6) is None and archive.get(15, 5, 7) == road_tile()


def test_other_cars_do_not_see_or_ask_for_maps(tmp_path):
  host = Host({})
  owner = NavMapsOwner(parked=lambda: True, supported=lambda: False, root=tmp_path, opener=host)
  assert owner.snapshot()['supported'] is False and owner.index_thread is None and host.asked == []


def test_offline_keeps_the_saved_list(setup):
  _, host, _, root, _, _ = setup
  def offline(request, timeout):
    raise OSError('offline')
  owner = NavMapsOwner(parked=lambda: True, supported=lambda: True, root=root, opener=offline, clock=time.monotonic)
  owner.snapshot()
  owner.index_thread.join()
  result = owner.snapshot()
  assert [r['id'] for r in result['regions']] == ['ca-on']
  assert 'could not reach' in result['error'] and 'saved earlier' in result['error']


def test_unreadable_list_does_not_blame_the_internet(tmp_path):
  def broken(request, timeout):
    raise ValueError('not a list')
  owner = NavMapsOwner(parked=lambda: True, supported=lambda: True, root=tmp_path, opener=broken, clock=time.monotonic)
  owner.snapshot()
  owner.index_thread.join()
  error = owner.snapshot()['error']
  assert 'could not read' in error and 'saved earlier' not in error


@pytest.mark.parametrize('change', [{'id': '../x'}, {'size': 0}, {'size': True}, {'sha256': 'x'}, {'name': ''}, {'country': 3}])
def test_bad_lists_are_refused(change):
  row = {'id': 'ca-on', 'name': 'Ontario', 'country': 'Canada', 'size': 5, 'sha256': 'a' * 64}
  ids = ['ca-on', 'ie', 'de-northrhinewestphalia']
  assert list(validate_index({'version': 1, 'regions': [{**row, 'id': mid} for mid in ids]})) == ids
  with pytest.raises(ValueError):
    validate_index({'version': 1, 'regions': [{**row, **change}]})
  with pytest.raises(ValueError):
    validate_index({'version': 1, 'regions': [row, row]})


@pytest.mark.parametrize('payload', [[], {}, {'action': 'x'}, {'action': 'download'}, {'action': 'download', 'id': '../x'},
                                     {'action': 'download', 'id': 'us-zz'}, {'action': 'cancel', 'id': 'ca-on'}])
def test_bad_requests_are_refused(setup, payload):
  with pytest.raises(ValueError):
    setup[0].action(payload)
