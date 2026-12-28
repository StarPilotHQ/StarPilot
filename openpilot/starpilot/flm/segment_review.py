"""One parked, review-only request. Separate from the automatic learning queue."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from openpilot.starpilot.flm.training_report import report_path

MAX_BYTES = 32_768
MAX_AGE_SECONDS = 3_600
ROUTE_ID = re.compile(r'[0-9a-f]{8}--[0-9a-f]{10}')


def _path():
  return report_path().with_suffix('.segment.json')


def snapshot(path):
  try:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
      info = os.fstat(stream.fileno())
      if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > MAX_BYTES:
        return None
      result = json.loads(stream.read(MAX_BYTES + 1))
    if not isinstance(result, dict) or not 0 <= time.monotonic() - result.get('requested', -MAX_AGE_SECONDS) <= MAX_AGE_SECONDS:
      return None
    return result
  except (OSError, ValueError, TypeError, RecursionError, OverflowError):
    return None


@contextmanager
def _lock(path):
  fd = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
  try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    yield
  finally:
    os.close(fd)


def _write(path, result):
  body = json.dumps(result, allow_nan=False, separators=(',', ':')).encode()
  if len(body) > MAX_BYTES:
    raise ValueError('Segment review result is too large')
  fd, temporary = tempfile.mkstemp(prefix='.flm-segment-', dir=path.parent)
  try:
    with os.fdopen(fd, 'wb') as stream:
      stream.write(body)
    os.replace(temporary, path)
  finally:
    Path(temporary).unlink(missing_ok=True)


def request(payload, preference, authorized, *, path=None):
  if (not isinstance(payload, dict) or set(payload) != {'routeId', 'segment'} or type(payload['routeId']) is not str
      or not ROUTE_ID.fullmatch(payload['routeId']) or type(payload['segment']) is not int or not 0 <= payload['segment'] < 2048):
    raise ValueError('Choose one local recording segment')
  path = _path() if path is None else path
  try:
    with _lock(path):
      choice = preference()
      if not authorized() or not choice['valid'] or choice['parked'] is not True or choice.get('controller') != 'torque':
        raise ValueError('Park a vehicle with torque steering to analyze a segment')
      if (existing := snapshot(path)) is not None and existing.get('state') in ('queued', 'running'):
        raise ValueError('A segment review is already queued')
      result = {**payload, 'vehicle': choice['vehicle'], 'requested': time.monotonic(), 'state': 'queued'}
      _write(path, result)
      return result
  except BlockingIOError:
    raise ValueError('A segment review is already running') from None


def visible_snapshot(preference):
  result = snapshot(_path())
  if result is not None and preference.get('valid') and result.get('vehicle') == preference.get('vehicle'):
    return result
  return None


def run_pending(worker, *, path=None, review=None):
  path = _path() if path is None else path
  if (job := snapshot(path)) is None or job.get('state') not in ('queued', 'running'):
    return
  if review is None:
    review = _review
  try:
    with _lock(path):
      if snapshot(path) != job or not worker.permitted():
        return
      _write(path, {**job, 'state': 'running'})
      try:
        review_result = review(worker, job)
        if not worker.permitted():
          raise ValueError('Park again to analyze this segment')
        result = {**job, 'state': 'complete', **review_result}
      except (OSError, RuntimeError, ValueError) as error:
        result = {**job, 'state': 'failed', 'reason': str(error)[:180]}
      _write(path, result)
  except BlockingIOError:
    return


def _review(worker, job):
  from opendbc.car.structs import car
  from openpilot.starpilot.flm.learned_lifecycle import decode
  from openpilot.starpilot.flm.manual_coordinates import selected_manual
  from openpilot.starpilot.flm.offroad_partial import analyze_partial
  from openpilot.starpilot.flm.review_settings import review_evidence_start
  from openpilot.starpilot.flm.offroad_store import KEY, MAX_BYTES as SETTINGS_BYTES, NAMESPACE
  from openpilot.starpilot.flm.offroad_worker import (
    SETTINGS, ZERO, VehicleIdentityUnavailable, observed_profile_reports, recorded_recommendations, recorded_source_contract,
  )
  from openpilot.starpilot.galaxy.drive_analysis import _recorded_model
  from openpilot.starpilot.galaxy.flm_training_results import FlmTrainingResults
  from openpilot.starpilot.saved_source import read_saved
  from openpilot.starpilot.schema_cache import inspect_cache

  def settings():
    result = {key: read_saved(worker.params, key, SETTINGS_BYTES) for key in SETTINGS}
    result['CarParamsPersistent'] = read_saved(worker.params, 'CarParamsPersistent', 1024 * 1024)
    if not all(readable for _, readable in result.values()):
      raise ValueError('Current steering settings are unavailable')
    return result

  preference = FlmTrainingResults(params=worker.params).preference
  choice = preference()
  if not choice['valid'] or not choice['parked'] or choice.get('controller') != 'torque' or choice['vehicle'] != job['vehicle']:
    raise ValueError('Park the vehicle selected for this review')
  before = settings()
  raw = before['CarParamsPersistent'][0]
  payload = inspect_cache('CarParamsPersistent', raw).payload if raw is not None else None
  if payload is None:
    raise ValueError('Current vehicle setup is unavailable')

  with car.CarParams.from_bytes(payload, traversal_limit_in_words=1024 * 1024 // 8) as cp:
    manual = selected_manual(cp, worker.params)
    try:
      scope = worker.scope_for(cp, worker.params)
    except VehicleIdentityUnavailable:
      scope, row = None, None
    else:
      row = decode(before[KEY][0]).get(NAMESPACE, {}).get(scope.key())
  locked = () if manual is None else manual.locked
  current = dict(ZERO) | ({} if manual is None else manual.starting_values) if row is None else dict(row['values'])

  def prior(recorded):
    if str(recorded.carFingerprint) != job['vehicle']:
      raise ValueError('This segment belongs to a different vehicle')
    return current

  models = set()

  def record_model(events):
    for evt in events:
      if evt.which() == 'initData' and (model := _recorded_model(evt.initData)):
        models.add(model)

  assessment = analyze_partial(worker.root, job['routeId'], prior, permitted=worker.permitted, selected_segment=job['segment'], on_segment=record_model)
  report = assessment.report()
  if scope is not None and scope.controller_domain == 'torque':
    from openpilot.starpilot.flm.offroad_stable_bridge import StableRouteSelector

    observed = [(group['original_tracking_context_sha256'], source)
                for group in assessment.diagnostic_groups for source in group.get('observed_sources', ())
                if source['metadata']['domain'] == 'lateral_acceleration'
                and recorded_source_contract(assessment.cp, source['metadata'], scope, worker.params) is not None]
    if observed or any(group.get('observed_original_windows') for group in assessment.groups):
      selector = StableRouteSelector(assessment, worker.root, current, scope, permitted=worker.permitted)
      report['observed_profile_reports'] = observed_profile_reports(
        assessment, worker.root, current, scope, worker.params, selector=selector, raw_observed=observed, permitted=worker.permitted,
      )
  started = review_evidence_start(report)
  cutoffs = {} if manual is None else dict(manual.accepted_at_ns)
  findings = [row for row in recorded_recommendations(assessment, current, report)
              if row['parameter'] not in locked and row['target'] is not None and started > cutoffs.get(row['parameter'], -1)]
  if preference() != choice or settings() != before or not worker.permitted():
    raise ValueError('Vehicle setup changed during review')
  return {'findings': findings, 'model': next(iter(models)) if len(models) == 1 else None}
