"""Galaxy log analysis in a short-lived child process, so decode memory returns to the OS."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

WORKER = (sys.executable, '-m', 'openpilot.starpilot.galaxy.isolated_analysis')
STARTUP_SECONDS = 10.0
MAX_MESSAGE_BYTES = 1_000_000
POLL_SECONDS = .25
OFFROAD_CHECK_SECONDS = 1.0


class IsolatedCancelled(Exception):
  pass


class IsolatedFailed(Exception):
  def __init__(self, kind: str, message: str):
    super().__init__(message)
    self.kind = kind


def run(request: dict, *, permitted: Callable[[], bool], timeout: float, spawn=subprocess.Popen,
        clock=time.monotonic, worker=WORKER) -> object:
  """Return the child's result; IsolatedCancelled when denied or past timeout."""
  if not permitted():
    raise IsolatedCancelled
  pending = json.dumps(request, separators=(',', ':')).encode()
  deadline = clock() + timeout
  try:
    process = spawn(list(worker), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True)
  except OSError as error:
    raise IsolatedFailed('OSError', 'Analysis worker unavailable') from error
  try:
    while True:
      try:
        body, _ = process.communicate(input=pending, timeout=POLL_SECONDS)
        break
      except subprocess.TimeoutExpired:
        pending = None
        if not permitted() or clock() >= deadline:
          raise IsolatedCancelled from None
  finally:
    if process.poll() is None:
      process.kill()
      try:
        process.communicate(timeout=5)
      except (subprocess.TimeoutExpired, OSError, ValueError):
        pass
  if process.returncode != 0 or not body or len(body) > MAX_MESSAGE_BYTES:
    raise IsolatedFailed('RuntimeError', 'Analysis worker failed')
  try:
    reply = json.loads(body)
  except ValueError as error:
    raise IsolatedFailed('RuntimeError', 'Analysis worker reply is invalid') from error
  if not isinstance(reply, dict) or ('error' not in reply and 'result' not in reply):
    raise IsolatedFailed('RuntimeError', 'Analysis worker reply is invalid')
  if 'error' in reply:
    raise IsolatedFailed(str(reply['error'])[:80], str(reply.get('message', ''))[:200])
  return reply['result']


def _named_error(kind: str, message: str) -> Exception:
  # Drive-stats failure reasons use the exception name.
  if not kind.isidentifier():
    return RuntimeError(message)
  import builtins
  known = getattr(builtins, kind, None)
  if isinstance(known, type) and issubclass(known, Exception):
    return known(message)
  return type(kind, (RuntimeError,), {})(message)


def analyze_recorded_route(root, route: dict, *, permitted: Callable[[], bool], **kwargs) -> dict:
  """drive_analysis.analyze_recorded_route, decoded in a child process."""
  from openpilot.starpilot.galaxy.drive_analysis import empty_result, route_deadline_seconds
  segments = route.get('segments', []) if isinstance(route, dict) else []
  timeout = route_deadline_seconds(len(segments) if isinstance(segments, list) else 0) + STARTUP_SECONDS
  try:
    result = run({'job': 'route', 'root': str(root), 'route': route}, permitted=permitted, timeout=timeout, **kwargs)
  except IsolatedCancelled:
    result = empty_result(route)
    result['reason'] = 'Analysis cancelled'
    return result
  except IsolatedFailed as error:
    raise _named_error(error.kind, str(error)) from None
  if not isinstance(result, dict):
    raise ValueError('Invalid route analysis')
  return result


class IsolatedSegmentSummary:
  """SegmentSummary.snapshot, decoded in a child process."""

  def __init__(self, root, **kwargs):
    self.root = root
    self.kwargs = kwargs
    self._lock = threading.Lock()

  def snapshot(self, segment_name: str, *, permitted: Callable[[], bool]) -> dict:
    from openpilot.starpilot.galaxy.segment_summary import MAX_ANALYSIS_SECONDS, SegmentSummaryChanged, SegmentSummaryUnavailable
    if not self._lock.acquire(blocking=False):
      raise SegmentSummaryUnavailable('Another segment is being read')
    try:
      result = run({'job': 'segment', 'root': str(self.root), 'segment': segment_name}, permitted=permitted,
                   timeout=MAX_ANALYSIS_SECONDS + STARTUP_SECONDS, **self.kwargs)
    except IsolatedCancelled:
      raise SegmentSummaryUnavailable('Summary is no longer available') from None
    except IsolatedFailed as error:
      errors = {'SegmentSummaryChanged': SegmentSummaryChanged, 'SegmentSummaryUnavailable': SegmentSummaryUnavailable,
                'ValueError': ValueError}
      raise errors.get(error.kind, SegmentSummaryUnavailable)(str(error)) from None
    finally:
      self._lock.release()
    if not isinstance(result, dict):
      raise SegmentSummaryUnavailable('Recorded segment details are unavailable')
    return result


def serve(job: Callable[[dict, int], object]) -> int:
  """Child entry point: one JSON request on stdin, one JSON reply on stdout."""
  parent = os.getppid()
  try:
    import ctypes
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
  except (OSError, AttributeError):
    pass  # Not Linux.
  if parent == 1:
    return 1
  try:
    os.nice(10)
  except OSError:
    pass
  try:
    request = json.loads(sys.stdin.buffer.read(MAX_MESSAGE_BYTES))
    if not isinstance(request, dict):
      raise ValueError('Invalid request')
    reply = {'result': job(request, parent)}
  except Exception as error:
    reply = {'error': type(error).__name__, 'message': str(error)[:200]}
  sys.stdout.buffer.write(json.dumps(reply, separators=(',', ':')).encode())
  sys.stdout.buffer.flush()
  return 0


def _offroad_check(parent: int) -> Callable[[], bool]:
  from openpilot.common.params import Params
  params = Params()
  checked = [float('-inf')]
  offroad = [False]

  def allowed() -> bool:
    if os.getppid() != parent:
      return False
    now = time.monotonic()
    if now - checked[0] >= OFFROAD_CHECK_SECONDS:
      try:
        offroad[0] = bool(params.get_bool('IsOffroad'))
      except (OSError, ValueError):
        offroad[0] = False
      checked[0] = now
    return offroad[0]
  return allowed


def _job(request: dict, parent: int):
  root = Path(request['root'])
  if request.get('job') == 'route':
    from openpilot.starpilot.galaxy.drive_analysis import analyze_recorded_route as analyze
    return analyze(root, request['route'], permitted=_offroad_check(parent))
  if request.get('job') == 'segment':
    from openpilot.starpilot.galaxy.segment_summary import SegmentSummary
    return SegmentSummary(root).snapshot(request['segment'], permitted=lambda: os.getppid() == parent)
  raise ValueError('Unknown analysis job')


if __name__ == '__main__':
  sys.exit(serve(_job))
