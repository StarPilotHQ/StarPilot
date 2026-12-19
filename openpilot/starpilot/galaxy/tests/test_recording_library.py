import os
import errno
import fcntl
import io
import tarfile
import http.client
import json
import threading
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openpilot.common.test import require_value
from openpilot.starpilot.galaxy.drive_history import DriveHistory
from openpilot.starpilot.galaxy.recording_library import RecordingLibrary, attribute
from openpilot.starpilot.galaxy.recording_media import RecordingMediaChanged, VerifiedRoute

ROUTE = '00000042--abcdef1234'


class RecordingAttributeTest(unittest.TestCase):
  def test_missing_host_xattr_api_has_no_metadata(self):
    with patch.dict(vars(os)):
      vars(os).pop('getxattr', None)
      self.assertEqual(attribute(42, 'user.preserve'), b'')

  def test_supported_xattr_api_preserves_recorded_metadata(self):
    with patch.object(os, 'getxattr', return_value=b'1', create=True) as getxattr:
      self.assertEqual(attribute(42, 'user.preserve'), b'1')
    getxattr.assert_called_once_with(42, 'user.preserve')

  def test_missing_attribute_is_empty_but_permission_failure_propagates(self):
    for code in (errno.ENODATA, errno.ENOTSUP):
      with patch.object(os, 'getxattr', side_effect=OSError(code, 'unavailable'), create=True):
        self.assertEqual(attribute(42, 'user.preserve'), b'')
    with patch.object(os, 'getxattr', side_effect=OSError(errno.EACCES, 'denied'), create=True):
      with self.assertRaises(PermissionError):
        attribute(42, 'user.preserve')


class RecordingLibraryTest(unittest.TestCase):
  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.root = Path(self.temp.name)
    self.segment = self.root / (ROUTE + '--0')
    self.segment.mkdir()
    (self.segment / 'rlog.zst').write_bytes(b'log')
    (self.segment / 'fcamera.hevc').write_bytes(b'camera')
    self.history = DriveHistory(self.root)
    self.library = RecordingLibrary(self.history)

  def test_empty_auxiliary_files_do_not_block_verified_downloads_or_cleanup(self):
    for filename in ('qcamera.ts', 'qlog.zst'):
      (self.segment / filename).touch()
    detail = self.history.detail(ROUTE)
    self.assertTrue(detail['inventoryComplete'])
    self.assertFalse(detail['playable'], 'replay keeps its stricter source checks')
    self.assertFalse(detail['segments'][0]['files']['qcamera'])
    self.assertFalse(detail['segments'][0]['files']['qlog'])
    source = VerifiedRoute(self.root, ROUTE, 'fcamera')
    try:
      self.assertTrue(source.current())
      self.assertEqual([item.source_name for item in source.sources], ['fcamera.hevc'])
    finally:
      source.close()
    lease = self.library.open_archive(ROUTE, permitted=lambda: True)
    try:
      with tarfile.open(fileobj=io.BytesIO(os.pread(lease.video_fd, lease.size, 0))) as archive:
        self.assertEqual(archive.getnames(), [f'{ROUTE}--0/rlog.zst'])
    finally:
      lease.close()
    self.library.action({'action': 'rename', 'routeId': ROUTE, 'name': 'Recovered drive'}, permitted=lambda: True)
    self.assertEqual(os.getxattr(self.segment, 'user.galaxy.name'), b'Recovered drive')
    self.library.action({'action': 'preserve', 'routeId': ROUTE, 'preserved': True}, permitted=lambda: True)
    self.assertEqual(os.getxattr(self.segment, 'user.preserve'), b'1')
    self.library.action({'action': 'delete', 'routeId': ROUTE, 'confirmed': True}, permitted=lambda: True)
    self.assertFalse(self.segment.exists())

  def test_selected_route_inventory_and_archive_are_complete_beyond_list_limit(self):
    self.history = DriveHistory(self.root, max_segments_per_route=64, max_segments=64)
    self.library = RecordingLibrary(self.history)
    for number in range(1, 70):
      folder = self.root / f'{ROUTE}--{number}'
      folder.mkdir()
      (folder / 'rlog.zst').write_bytes(b'log')
    self.assertEqual(self.history.snapshot()['routes'][0]['segmentCount'], 64)
    detail = self.history.detail(ROUTE)
    self.assertTrue(detail['inventoryComplete'])
    self.assertEqual(detail['segmentCount'], 70)
    self.assertEqual(detail['videoBytes']['fcamera'], len(b'camera'))
    lease = self.library.open_archive(ROUTE, permitted=lambda: True)
    try:
      with tarfile.open(fileobj=io.BytesIO(os.pread(lease.video_fd, lease.size, 0))) as archive:
        self.assertEqual(len(archive.getnames()), 70)
        self.assertIn(f'{ROUTE}--69/rlog.zst', archive.getnames())
    finally:
      lease.close()
    self.library.action({'action': 'rename', 'routeId': ROUTE, 'name': 'Long drive'}, permitted=lambda: True)
    self.assertEqual(os.getxattr(self.root / f'{ROUTE}--69', 'user.galaxy.name'), b'Long drive')
    self.library.action({'action': 'preserve', 'routeId': ROUTE, 'preserved': True}, permitted=lambda: True)
    self.assertEqual(os.getxattr(self.root / f'{ROUTE}--69', 'user.preserve'), b'1')

  def test_empty_only_tail_does_not_block_route_management(self):
    tail = self.root / f'{ROUTE}--1'
    tail.mkdir()
    (tail / 'rlog.zst').touch()
    detail = self.history.detail(ROUTE)
    self.assertTrue(detail['inventoryComplete'])
    self.assertFalse(detail['playable'])
    self.library.action({'action': 'rename', 'routeId': ROUTE, 'name': 'Recovered drive'}, permitted=lambda: True)
    self.assertEqual(os.getxattr(tail, 'user.galaxy.name'), b'Recovered drive')
    self.library.action({'action': 'preserve', 'routeId': ROUTE, 'preserved': True}, permitted=lambda: True)
    self.assertEqual(os.getxattr(tail, 'user.preserve'), b'1')
    self.library.action({'action': 'delete', 'routeId': ROUTE, 'confirmed': True}, permitted=lambda: True)
    self.assertFalse(self.segment.exists())
    self.assertFalse(tail.exists())

  def test_cache_invalidation_happens_after_validation_before_deletion(self):
    payload = {'action': 'delete', 'routeId': ROUTE, 'confirmed': True}
    invalidations = []
    with self.assertRaises(ValueError):
      self.library.action({**payload, 'confirmed': False}, permitted=lambda: True, before_delete=invalidations.append)
    self.assertEqual(invalidations, [])
    def busy(route_id):
      invalidations.append(route_id)
      raise ValueError('download in progress')
    with self.assertRaises(ValueError):
      self.library.action(payload, permitted=lambda: True, before_delete=busy)
    self.assertEqual(invalidations, [ROUTE])
    self.assertTrue(self.segment.exists())

  def test_metadata_rename_preserve_delete_and_legacy_names(self):
    (self.segment / 'Old_name').touch()
    self.assertEqual(self.library.describe(self.history.snapshot())['routes'][0]['displayName'], 'Old_name')
    self.library.action({'action': 'rename', 'routeId': ROUTE, 'name': 'Trip to the beach'}, permitted=lambda: True)
    self.library.action({'action': 'preserve', 'routeId': ROUTE, 'preserved': True}, permitted=lambda: True)
    route = self.library.describe(self.history.snapshot())['routes'][0]
    self.assertEqual(route['displayName'], 'Trip to the beach')
    self.assertTrue(route['preserved'])
    self.assertEqual(route['segments'][0]['logFiles'], ['rlog.zst'])
    self.assertEqual(os.getxattr(self.segment, 'user.preserve'), b'1')
    with self.assertRaises(ValueError):
      self.library.action({'action': 'delete', 'routeId': ROUTE, 'confirmed': False}, permitted=lambda: True)
    self.library.action({'action': 'delete', 'routeId': ROUTE, 'confirmed': True}, permitted=lambda: True)
    self.assertFalse(self.segment.exists())

  def test_authority_active_segment_and_late_lock_prevent_deletion(self):
    payload = {'action': 'delete', 'routeId': ROUTE, 'confirmed': True}
    with self.assertRaises(PermissionError):
      self.library.action(payload, permitted=lambda: False)
    active = self.root / (ROUTE + '--1')
    active.mkdir()
    (active / 'rlog.lock').touch()
    with self.assertRaises(ValueError):
      self.library.action(payload, permitted=lambda: True)
    self.assertTrue(self.segment.exists())
    (active / 'rlog.lock').unlink()
    active.rmdir()
    calls = 0
    def permitted():
      nonlocal calls
      calls += 1
      if calls == 2:
        (self.segment / 'rlog.lock').touch()
      return True
    with self.assertRaises(PermissionError):
      self.library.action(payload, permitted=permitted)
    self.assertTrue((self.segment / 'fcamera.hevc').exists())

  def test_bulk_delete_keeps_preserved_routes_unless_explicitly_included(self):
    self.library.action({'action': 'preserve', 'routeId': ROUTE, 'preserved': True}, permitted=lambda: True)
    other = self.root / '00000043--abcdef1234--0'
    other.mkdir()
    (other / 'fcamera.hevc').write_bytes(b'camera')
    result = self.library.action({'action': 'delete-all', 'confirmed': True, 'includePreserved': False}, permitted=lambda: True)
    self.assertEqual(result['deleted'], 1)
    self.assertTrue(self.segment.exists())
    self.assertFalse(other.exists())
    self.library.action({'action': 'delete-all', 'confirmed': True, 'includePreserved': True}, permitted=lambda: True)
    self.assertFalse(self.segment.exists())

  def test_bulk_delete_ignores_display_limit_and_corrupt_media_but_skips_busy_routes(self):
    self.library = RecordingLibrary(DriveHistory(self.root, max_segments_per_route=1, max_segments=1, max_routes=1))
    tail = self.root / f'{ROUTE}--1'
    tail.mkdir()
    (tail / 'rlog.zst').touch()
    busy = self.root / '00000043--abcdef1234--1'
    busy.mkdir()
    (busy / 'rlog.lock').touch()
    busy_sibling = self.root / '00000043--abcdef1234--0'
    busy_sibling.mkdir()
    (busy_sibling / 'qlog.zst').touch()
    unrelated = self.root / 'other-file'
    unrelated.write_text('keep')
    link = self.root / '00000044--abcdef1234--0'
    link.symlink_to(busy_sibling, target_is_directory=True)
    replayed = self.root / '00000045--abcdef1234--0'
    replayed.mkdir()
    fd = os.open(replayed, os.O_RDONLY)
    self.addCleanup(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    self.assertTrue(self.library.history.snapshot()['scanIncomplete'])
    cleared = []
    result = self.library.action({'action': 'delete-all', 'confirmed': True, 'includePreserved': True},
                                 permitted=lambda: True, before_delete=cleared.append)
    self.assertEqual(result, {'saved': True, 'deleted': 1, 'skipped': 3})
    self.assertEqual(cleared, [ROUTE])
    self.assertFalse(self.segment.exists())
    self.assertFalse(tail.exists())
    self.assertTrue(busy.exists() and busy_sibling.exists() and replayed.exists())
    self.assertTrue(link.is_symlink())
    self.assertEqual(unrelated.read_text(), 'keep')

  def test_log_archive_contents_and_changed_sources(self):
    lease = self.library.open_archive(ROUTE, permitted=lambda: True)
    try:
      with tarfile.open(fileobj=io.BytesIO(os.pread(lease.video_fd, lease.size, 0))) as archive:
        self.assertEqual(archive.getnames(), [ROUTE + '--0/rlog.zst'])
        self.assertEqual(require_value(archive.extractfile(archive.getnames()[0])).read(), b'log')
      self.assertTrue(lease.source.current())
      (self.segment / 'rlog.lock').touch()
      self.assertFalse(lease.source.current())
    finally:
      lease.close()
    (self.segment / 'rlog.lock').unlink()
    with self.assertRaises(RecordingMediaChanged):
      self.library.open_archive(ROUTE, permitted=lambda: False)
    with self.assertRaises(ValueError):
      self.library.open_archive('../escape', permitted=lambda: True)

  def test_authenticated_http_actions_inventory_and_original_downloads(self):
    from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
    from openpilot.starpilot.galaxy.server import make_server
    access = GalaxyAccessOwner(self.root / 'access')
    access.configure('password123', lambda: True)
    parked = True
    server = make_server(port=0, owner=access, recordings=self.history, parked=lambda: parked)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
    thread.start()
    def request(path, payload=None, cookie='', range_header=None):
      headers = {'Cookie': cookie}
      if payload is not None:
        headers.update({'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{server.server_port}'})
      if range_header:
        headers['Range'] = range_header
      connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
      try:
        connection.request('POST' if payload is not None else 'GET', path, json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        return response.status, response.read(), dict(response.getheaders())
      finally:
        connection.close()
    try:
      self.assertEqual(request('/api/recordings/action', {'action': 'delete', 'routeId': ROUTE, 'confirmed': True})[0], 401)
      _, _, headers = request('/api/auth/login', {'password': 'password123'})
      cookie = headers['Set-Cookie'].split(';', 1)[0]
      self.assertEqual(request('/api/recordings/action', {'action': 'rename', 'routeId': ROUTE, 'name': 'Vacation'}, cookie)[0], 200)
      status, body, _ = request('/api/recordings/local', cookie=cookie)
      self.assertEqual(status, 200)
      self.assertEqual(json.loads(body)['routes'][0]['displayName'], 'Vacation')
      status, body, _ = request(f'/api/recordings/detail?routeId={ROUTE}', cookie=cookie)
      self.assertEqual(status, 200)
      detail = json.loads(body)['route']
      self.assertEqual(detail['displayName'], 'Vacation')
      self.assertTrue(detail['inventoryComplete'])
      self.assertTrue(detail['footageDownloads']['fcamera'])
      self.assertTrue(detail['logArchiveAvailable'])
      self.assertNotIn('sourceFiles', detail['segments'][0])
      self.assertEqual(request(f'/api/recordings/detail?routeId={ROUTE}&routeId={ROUTE}', cookie=cookie)[0], 409)
      self.assertEqual(request(f'/api/recordings/files/{ROUTE}--0/rlog.zst', cookie=cookie)[:2], (200, b'log'))
      status, body, _ = request(f'/api/recordings/logs/{ROUTE}', cookie=cookie)
      self.assertEqual(status, 200)
      with tarfile.open(fileobj=io.BytesIO(body)) as archive:
        self.assertEqual(require_value(archive.extractfile(ROUTE + '--0/rlog.zst')).read(), b'log')
      parked = False
      self.assertEqual(request('/api/recordings/action', {'action': 'delete', 'routeId': ROUTE, 'confirmed': True}, cookie)[0], 409)
      self.assertTrue(self.segment.exists())
      self.assertEqual(request('/api/auth/logout', {}, cookie)[0], 200)
      self.assertEqual(request(f'/api/recordings/files/{ROUTE}--0/rlog.zst', cookie=cookie)[0], 401)
    finally:
      server.shutdown()
      thread.join(2)
      server.server_close()
