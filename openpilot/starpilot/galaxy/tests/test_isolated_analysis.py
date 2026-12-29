"""Galaxy analysis in a short-lived child process: results, cancellation and error mapping."""

from pathlib import Path
import sys
import tempfile
import time
import unittest

from openpilot.starpilot.galaxy.isolated_analysis import (IsolatedCancelled, IsolatedFailed, IsolatedSegmentSummary,
                                                          analyze_recorded_route, run)
from openpilot.starpilot.galaxy.segment_summary import SegmentSummary, SegmentSummaryChanged, SegmentSummaryUnavailable
from openpilot.starpilot.galaxy.tests.test_segment_summary import NAME, car, control, write


def script(body: str) -> tuple[str, ...]:
  return (sys.executable, '-c', 'import json, sys, time\nrequest = json.loads(sys.stdin.read())\n' + body)


class RunTest(unittest.TestCase):
  def test_result_round_trips_through_child(self):
    worker = script("print(json.dumps({'result': {'echo': request['value']}}))")
    self.assertEqual(run({'value': [1, 'a']}, permitted=lambda: True, timeout=30, worker=worker), {'echo': [1, 'a']})

  def test_large_request_and_reply_do_not_deadlock(self):
    worker = script("sys.stdout.write(json.dumps({'result': 'x' * 300000}))")
    self.assertEqual(run({'pad': 'y' * 300000}, permitted=lambda: True, timeout=30, worker=worker), 'x' * 300000)

  def test_error_reply_keeps_name_and_message(self):
    worker = script("print(json.dumps({'error': 'KeyError', 'message': 'missing'}))")
    with self.assertRaises(IsolatedFailed) as caught:
      run({}, permitted=lambda: True, timeout=30, worker=worker)
    self.assertEqual((caught.exception.kind, str(caught.exception)), ('KeyError', 'missing'))

  def test_crash_oversize_and_garbage_replies_fail(self):
    for body in ("sys.exit(3)", "sys.stdout.write('x' * 1000001)", "print('not json')", "print('[1]')"):
      with self.subTest(body=body), self.assertRaises(IsolatedFailed):
        run({}, permitted=lambda: True, timeout=30, worker=script(body))

  def test_denial_kills_the_child_promptly(self):
    allowed = [True]
    spawned = []

    def spawn(*args, **kwargs):
      import subprocess
      process = subprocess.Popen(*args, **kwargs)
      spawned.append(process)
      allowed[0] = False
      return process

    started = time.monotonic()
    with self.assertRaises(IsolatedCancelled):
      run({}, permitted=lambda: allowed[0], timeout=30, worker=script("time.sleep(30)"), spawn=spawn)
    self.assertLess(time.monotonic() - started, 5)
    self.assertIsNotNone(spawned[0].poll())

  def test_timeout_kills_the_child(self):
    with self.assertRaises(IsolatedCancelled):
      run({}, permitted=lambda: True, timeout=.5, worker=script("time.sleep(30)"))

  def test_denied_before_start_spawns_nothing(self):
    def spawn(*args, **kwargs):
      raise AssertionError('spawned')
    with self.assertRaises(IsolatedCancelled):
      run({}, permitted=lambda: False, timeout=30, spawn=spawn)


class RouteAnalyzerTest(unittest.TestCase):
  def test_cancelled_returns_the_in_process_cancelled_result(self):
    route = {'routeId': '00000042--abcdef1234', 'segments': []}
    result = analyze_recorded_route(Path('/tmp'), route, permitted=lambda: False)
    self.assertEqual(result['routeId'], route['routeId'])
    self.assertEqual(result['reason'], 'Analysis cancelled')
    self.assertFalse(result['complete'])
    self.assertFalse(result['partial'])

  def test_failures_keep_their_exception_names(self):
    for kind, expected in (('KeyError', KeyError), ('OSError', OSError), ('ZstdError', RuntimeError), ('not a name', RuntimeError)):
      worker = script(f"print(json.dumps({{'error': {kind!r}, 'message': 'boom'}}))")
      with self.subTest(kind=kind), self.assertRaises(expected) as caught:
        analyze_recorded_route(Path('/tmp'), {'routeId': 'r', 'segments': []}, permitted=lambda: True, worker=worker)
      if kind.isidentifier():
        self.assertEqual(type(caught.exception).__name__, kind)


class SegmentSummaryTest(unittest.TestCase):
  def test_child_result_matches_in_process_summary(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory).resolve()
      write(root, [car(1_000_000_000, 0), control(1_000_000_000, True, False),
                   car(2_000_000_000, 10), control(2_000_000_000, True, True),
                   car(3_000_000_000, 10), control(3_000_000_000, False, True)])
      inline = SegmentSummary(root).snapshot(NAME, permitted=lambda: True)
      self.assertEqual(IsolatedSegmentSummary(root).snapshot(NAME, permitted=lambda: True), inline)

  def test_child_errors_keep_http_distinctions(self):
    for kind, expected in (('SegmentSummaryChanged', SegmentSummaryChanged), ('SegmentSummaryUnavailable', SegmentSummaryUnavailable),
                           ('ValueError', ValueError), ('KeyError', SegmentSummaryUnavailable)):
      worker = script(f"print(json.dumps({{'error': {kind!r}, 'message': 'x'}}))")
      with self.subTest(kind=kind), self.assertRaises(expected) as caught:
        IsolatedSegmentSummary(Path('/tmp'), worker=worker).snapshot(NAME, permitted=lambda: True)
      if expected is SegmentSummaryUnavailable:
        self.assertNotIsInstance(caught.exception, SegmentSummaryChanged)

  def test_invalid_selection_is_value_error_from_real_child(self):
    with tempfile.TemporaryDirectory() as directory:
      with self.assertRaises(ValueError):
        IsolatedSegmentSummary(Path(directory).resolve()).snapshot('../x', permitted=lambda: True)

  def test_denial_is_unavailable(self):
    with self.assertRaises(SegmentSummaryUnavailable):
      IsolatedSegmentSummary(Path('/tmp')).snapshot(NAME, permitted=lambda: False)

  def test_one_summary_at_a_time(self):
    summary = IsolatedSegmentSummary(Path('/tmp'))
    summary._lock.acquire()
    try:
      with self.assertRaises(SegmentSummaryUnavailable):
        summary.snapshot(NAME, permitted=lambda: True)
    finally:
      summary._lock.release()


class WorkerTest(unittest.TestCase):
  def test_unknown_job_is_reported_not_raised(self):
    with self.assertRaises(IsolatedFailed) as caught:
      run({'job': 'other', 'root': '/tmp'}, permitted=lambda: True, timeout=30)
    self.assertEqual(caught.exception.kind, 'ValueError')


if __name__ == '__main__':
  unittest.main()
