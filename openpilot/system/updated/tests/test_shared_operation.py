"""Operation ownership is independent of which UI submits the request."""

from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest.mock import Mock

from openpilot.system.updated.tests.test_vendored_update import load_updater
from openpilot.starpilot.software.operation import operation


class TestSharedOperation(unittest.TestCase):
  def setUp(self):
    self.updated = load_updater()
    self.updater = self.updated.Updater()
    self.addCleanup(self.updater.close)
    self.updater.params.values['UpdaterTargetBranch'] = 'testing'
    self.helper = self.updated.WaitTimeHelper.__new__(self.updated.WaitTimeHelper)
    self.helper.ready_event = threading.Event()
    self.helper.request_lock = threading.RLock()
    self.helper.request_generation = 0
    self.helper.user_request = self.updated.UserRequest.NONE
    self.helper.fast_target = None
    self.helper.automatic_pending = False
    self.helper.processing = False
    self.helper.operations = self.updater
    self.helper.metadata = Mock()

  def state(self):
    return self.updater.params.get('UpdaterFastState')

  def test_simultaneous_clients_accept_exactly_one_operation(self):
    barrier = threading.Barrier(2)
    def submit():
      barrier.wait()
      try:
        self.helper._control_request('update', branch='testing', commit='a' * 40)
        return True
      except self.updated.UpdaterControlError:
        return False
    with ThreadPoolExecutor(2) as pool:
      self.assertEqual(sorted(pool.map(lambda _: submit(), range(2))), [False, True])
    self.assertEqual(self.helper.request_generation, 1)
    request = operation(self.state()['operation'])
    self.assertEqual(request['state'], 'pending')
    self.assertEqual(request['target'], 'testing')
    self.assertEqual(self.state()['stage'], 'preparing')

  def test_progress_and_metadata_keep_the_same_operation_id(self):
    self.helper._control_request('download-version', branch='testing', commit='a' * 40, selected_commit='b' * 40)
    request = self.state()['operation'].copy()
    self.updater.progress('agnos', 'Downloading and writing AGNOS system', percent=42)
    self.helper._control_request('check')
    self.helper.metadata.assert_called_once_with(branch=None, commit=None, download_after=False)
    self.assertEqual(self.state()['operation'], request)
    self.assertEqual(self.state()['percent'], 42)
    _, generation, _ = self.helper.current_request()
    self.helper.finish_request(generation)
    self.assertEqual(self.state()['operation'], dict(request, state='complete'))

  def test_error_and_restart_have_shared_terminal_state(self):
    self.helper._control_request('download')
    _, generation, _ = self.helper.current_request()
    self.helper.finish_request(generation, 'connection lost')
    failed = operation(self.state()['operation'])
    self.assertEqual((failed['state'], failed['error']), ('failed', 'connection lost'))
    self.helper._control_request('update', branch='testing', commit='a' * 40)
    pending = self.state()['operation'].copy()
    self.updated.recover_fast_state(self.updater.params)
    recovered = operation(self.state()['operation'])
    self.assertEqual(recovered['id'], pending['id'])
    self.assertEqual(recovered['state'], 'failed')
    self.assertIn('restarted', recovered['error'])

  def test_automatic_work_rejects_install_requests_without_losing_wakeup(self):
    _, generation, _ = self.helper.current_request()
    with self.assertRaises(self.updated.UpdaterControlError):
      self.helper._control_request('update', branch='testing', commit='a' * 40)
    self.helper.wake_automatic()
    self.assertFalse(self.helper.finish_request(generation))
    self.assertTrue(self.helper.ready_event.is_set())
    self.helper._control_request('update', branch='testing', commit='a' * 40)
    self.assertEqual(self.state()['operation']['state'], 'pending')

  def test_reboot_outcome_and_invalid_records(self):
    self.helper._control_request('update', branch='testing', commit='a' * 40)
    self.updater.params.put_bool('DoReboot', True)
    self.updater.finish_operation()
    request = self.state()['operation']
    self.assertEqual(operation(request)['outcome'], 'restarting')
    for invalid in (None, [], {}, dict(request, id='bad'), dict(request, state='running'), dict(request, error='x' * 513)):
      self.assertIsNone(operation(invalid))

  def test_conflict_retry_cannot_survive_updater_restart(self):
    self.helper._control_request('update', branch='testing', commit='a' * 40)
    self.updater.finish_operation(self.updated.CONFLICT_WARNING)
    request = operation(self.state()['operation'])
    self.assertEqual(request['expectedCommit'], 'a' * 40)
    self.updated.recover_fast_state(self.updater.params)
    self.assertNotEqual(operation(self.state()['operation'])['error'], self.updated.CONFLICT_WARNING)
