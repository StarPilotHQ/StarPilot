"""Automatic parked route tuning. Live optimization is deliberately deferred."""

import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time
import traceback
from typing import Any

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.flm.training_report import report_path, READ_MAX_BYTES, _report_bounded

REVIEW_FIELDS = ('completed_route', 'vehicle', 'analysis_counts', 'recorded_tracking', 'source_sha256', 'assessment_sha256',
                'recommendations', 'suggestions', 'suggestion_count', 'source_is_latest', 'latest_recording', 'skipped_routes',
                'partial_drive', 'partial_segments', 'omitted_segments', 'recommendation_sources', 'recommendation_assessments',
                'settings_waiting_for_a_new_drive')


class StatusReport:
  def __init__(self, *, path=None, clock_ns=time.monotonic_ns):
    self.path = report_path() if path is None else Path(path)
    self.clock_ns = clock_ns
    self.started = self.clock_ns()
    self.current: dict[str, Any] = {'status': 'collecting', 'reason': 'waiting_for_completed_drive', 'vehicle': ''}
    self.previous: dict[str, Any] = {}
    self.next_ns = 0
    self.diagnostics = None

  def set(self, value, *, diagnostic_value=None):
    review = value.get('pending_review', self.previous)
    if value.get('status') == 'unavailable' and not value.get('completed_route') and type(review) is dict and review:
      diagnostic_value = value if diagnostic_value is None else diagnostic_value
      value = {**{key: review[key] for key in REVIEW_FIELDS if key in review}, **value,
               'retained_analysis': False, 'retained_decision': review.get('reason', 'waiting_for_completed_drive')}
    changed = (self.current.get('status'), self.current.get('reason')) != (value.get('status'), value.get('reason'))
    self.current = dict(value)
    if self.diagnostics is not None:
      try:
        self.diagnostics.observe(value if diagnostic_value is None else diagnostic_value)
      except (OSError, ValueError, TypeError, AttributeError) as error:
        self.diagnostics.error = f'Diagnostic state could not be recorded: {type(error).__name__}'
    if value.get('completed_route') and value.get('status') not in ('fitting', 'unavailable'):
      self.previous = dict(value)
    if changed:
      self.next_ns = 0

  def analyzing(self, value):
    # Keep the last completed findings and saved values readable during a fit.
    # They are historical display data, never current application or permission.
    previous = {key: self.previous[key] for key in REVIEW_FIELDS if key in self.previous}
    if previous:
      previous['retained_decision'] = self.previous.get('retained_decision', self.previous.get('reason', 'waiting_for_completed_drive'))
      if self.previous.get('configuration_state') in ('ready_for_next_drive', 'accepted', 'accepted_after_drive', 'retained_after_drive', 'rolled_back'):
        for key in ('configuration_state', 'configured_values', 'saved_adjustments', 'qualification_summary'):
          if key in self.previous:
            previous[key] = self.previous[key]
    counts = value.get('analysis_counts', {})
    if type(counts) is not dict:
      counts = {}
    phase = {'loading_parked_analysis': 'preparing', 'analyzing_last_completed_drive': 'reading',
             'verifying_recorded_drive': 'verifying'}.get(value['reason'], 'checking')
    progress = value.get('analysis_progress', {'phase': phase,
      'completed': counts.get('original_segments_reviewed'), 'total': counts.get('original_segments_available')})
    # Later checking callbacks may omit progress, but belong to the same active recording.
    if phase == 'checking' and 'analysis_progress' not in value:
      prior_progress = self.current.get('analysis_progress', {})
      progress.update({key: prior_progress[key] for key in ('recording_position', 'recording_total') if key in prior_progress})
    self.set({**(previous or value), 'status': 'fitting', 'reason': value['reason'], 'retained_analysis': bool(previous),
              'analysis_progress': progress}, diagnostic_value={**value, 'status': 'fitting'})

  def restore(self, cache):
    """Recover historical display data, never a current tune or permission."""
    from types import SimpleNamespace
    from openpilot.starpilot.flm.offroad_worker import _recorded_values, recorded_recommendations, reported_checkpoint
    from openpilot.starpilot.flm.offroad_surface import route_values

    try:
      latest = cache.latest()
      if latest is None or type(latest.get('result')) is not dict:
        return
      result = dict(latest['result'])
      ordered = []
      for index, row in enumerate(cache.checkpoints()):
        value = row['result'].get('pending_review', row['result'])
        if 'assessment_sha256' not in value:
          continue
        document = cache.get(value['assessment_sha256'])
        source = document['assessment']['route']
        partial = document['kind'] == 'partial_assessment' and value.get('partial_drive') is True
        if (document['kind'] != 'completed_assessment' and not partial or source['route_id'] != value.get('completed_route')
            or source['source_sha256'] != value.get('source_sha256')):
          raise ValueError('Historical report source changed')
        stamp = source.get('last_intact_wall_ns') if partial else source.get('completed_wall_ns')
        if type(stamp) is int and stamp > 0:
          ordered.append((stamp, index, value))
      if ordered:
        result = dict(reported_checkpoint(cache, [value for _, _, value in sorted(ordered, key=lambda row: row[:2], reverse=True)]))
      if result.get('completed_route') and 'recommendations' not in result:
        saved = cache.get(result['assessment_sha256'])
        assessment = saved['assessment']
        route = assessment['route']
        if (saved['kind'] != 'completed_assessment' or route['route_id'] != result['completed_route']
            or route['source_sha256'] != result['source_sha256']):
          return
        groups = assessment.get('groups', ())
        if not groups or any(g['original_metadata']['cp_sha256'] != route['cp_sha256'] for g in groups):
          return
        baselines = [route_values(_recorded_values(g['original_metadata'])) for g in groups]
        if baselines and all(values == baselines[0] for values in baselines):
          inputs = SimpleNamespace(groups=groups, diagnostic_groups=assessment.get('diagnostic_groups', ()))
          result['recommendations'] = recorded_recommendations(inputs, baselines[0], assessment)
      self.previous = result
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
      pass  # The normal worker reports unreadable inputs; historical display is optional.

  def publish(self):
    now = self.clock_ns()
    if now < self.next_ns:
      return
    self.next_ns = now + 1_000_000_000
    value = self.current
    counts = value.get('analysis_counts', {})
    if type(counts) is not dict:
      counts = {}

    def count(key):
      value = counts.get(key, 0)
      return value if type(value) is int and 0 <= value < 2**63 else 0

    details: dict[str, Any] = {'Analysis runs while parked': True, 'Next-drive trial is reversible': True, 'Physical road improvement proven': False}
    progress = value.get('analysis_progress')
    if value.get('status') == 'fitting' and type(progress) is dict and progress.get('phase') in ('preparing', 'reading', 'verifying', 'checking'):
      completed, total = progress.get('completed'), progress.get('total')
      if not (type(completed) is int and type(total) is int and 0 <= completed <= total <= 180 and total > 0):
        completed = total = None
      details['Parked analysis progress'] = [progress['phase'], completed, total]
      position, recordings = progress.get('recording_position'), progress.get('recording_total')
      if type(position) is int and type(recordings) is int and 0 <= position <= recordings <= 8 and recordings > 0:
        details['Parked recording queue'] = [position, recordings]
    if value.get('vehicle_identity') == 'unavailable':
      details['Recorded vehicle identity'] = 'unavailable'
    if self.diagnostics is not None and self.diagnostics.error:
      details['Diagnostic persistence error'] = self.diagnostics.error
    if value.get('skipped_routes'):
      details['Skipped recorded drives'] = [list(row) for row in value['skipped_routes'][:16]]
    if value.get('partial_drive') is True:
      details['Drive analysis is partial'] = True
      details['Partial drive segments'] = value['partial_segments']
      details['Omitted recorded segments'] = value['omitted_segments'][:16]
    for key, title in (('source_sha256', 'Original completed route hash'), ('assessment_sha256', 'Offroad assessment hash')):
      if key in value:
        details[title] = value[key]
    from openpilot.starpilot.flm.canonical_surface_adapter import NAMES
    from openpilot.starpilot.flm.offroad_surface import CURVE_NAMES, route_values

    if 'completed_route' in value:
      details['Earlier analysis shown while updating'] = value.get('retained_analysis') is True
      details['Completed drive analyzed'] = value['completed_route']
      details['Earlier completed drive reviewed'] = value.get('source_is_latest') is False
      latest_recording = value.get('latest_recording')
      if type(latest_recording) is dict:
        details['Latest completed recording reviewed'] = latest_recording['completed_route']
        details['Latest recording analysis decision'] = latest_recording['reason']
        details['Findings retained from earlier drive'] = value['completed_route']
      details['Recorded steering observations'] = count('recorded_tracking')
      reviewed, available = count('original_segments_reviewed'), count('original_segments_available')
      if reviewed and available:
        details['Recorded drive coverage'] = f'{reviewed} of {available} original recorded segments reviewed'
      details['Joined steering observations'] = count('joined_tracking')
      details['Retained control windows'] = count('qualified_whole_windows')
      details['Retained tracking windows'] = count('stable_qualified_whole_windows')
      details['Drives in steering evidence history'] = count('evidence_drives')
      details['Control windows in steering evidence history'] = count('evidence_windows')
      details['Original controller observations'] = count('original_control_metadata_rows')
      details['Controller eligibility refusals'] = count('controller_fit_refusals')
      details['Automatic configuration changed'] = bool(value.get('configuration_changed', False))
      details['Analysis decision'] = value.get('retained_decision', value['reason'])
      details['Saved route adjustment count'] = value.get('saved_adjustments')
      details['Recorded steering response'] = value.get('recorded_tracking')
      checks = value.get('qualification_summary')
      if checks is not None:
        details['Controller and encoder check windows'] = [checks['passed'], checks['required']]
        details['Automatic tune refusal reasons'] = [list(row) for row in checks['refusals']]
      suggestions = value.get('suggestions', ())
      details['Recorded route suggestions'] = [[s['parameter'], s['delta'], s['whole_windows'], s['qualification']] for s in suggestions[:16]]
      details['Recorded suggestion count'] = value.get('suggestion_count', len(suggestions))
      details['More recorded suggestions omitted'] = value.get('suggestion_count', len(suggestions)) > len(suggestions)
      waiting = value.get('settings_waiting_for_a_new_drive')
      if type(waiting) is int and 0 < waiting <= 35:
        details['Settings waiting for a new drive'] = waiting
      if 'recommendations' in value:
        recommendations = value['recommendations'][:35]
        details['Recorded coordinate recommendations'] = [
          [s['parameter'], s['baseline'], s['target'], s['whole_windows'], s['reason']]
          for s in recommendations
        ]
        details['Recorded route suggestions'] = [
          [s['parameter'], s['target'] - s['baseline'], s['whole_windows'], 'controller_native_checks_not_passed']
          for s in recommendations if s['target'] is not None
        ][:16]
        details['Recorded suggestion count'] = len(recommendations)
        details['More recorded suggestions omitted'] = False
        if 'recommendation_sources' in value:
          details['Recorded suggestion sources'] = value['recommendation_sources']
        if 'recommendation_assessments' in value:
          details['Recorded suggestion assessments'] = value['recommendation_assessments']
    proposal = value.get('suggestion')
    if proposal is not None:
      details['Full surface coordinates'] = [[n, proposal['values'][n]] for n in NAMES]
      details['Active trial parameters'] = [proposal['parameter']]
      details['Suggested adjustment is not confirmed'] = True
      if all(n in proposal['values'] for n in CURVE_NAMES):
        details['Proposed friction-curve adjustments'] = [[n, proposal['values'][n]] for n in CURVE_NAMES]
    if 'configured_values' in value:
      details['Full surface coordinates'] = [[n, value['configured_values'][n]] for n in NAMES]
      if all(n in value['configured_values'] for n in CURVE_NAMES):
        details['Saved friction-curve adjustments'] = [[n, value['configured_values'][n]] for n in CURVE_NAMES]
      details['Saved route configuration state'] = value['configuration_state']
    actual_values = None
    if value.get('actual_coordinates') is not None:
      try:
        candidate = route_values(dict(value['actual_coordinates']))
        if tuple(candidate.items()) == tuple(value['actual_coordinates']):
          actual_values = candidate
      except (TypeError, ValueError, OverflowError):
        pass
    if actual_values is not None and 0 < value.get('actual_control_ns', 0) <= now <= value['actual_control_ns'] + 100_000_000:
      actual = actual_values
      details['Actual full surface coordinates'] = [[n, actual[n]] for n in NAMES]
      if all(n in actual for n in CURVE_NAMES):
        details['Actual friction-curve adjustments'] = [[n, actual[n]] for n in CURVE_NAMES]
      details['Actual route control timestamp'] = value['actual_control_ns']
      details['Native delivery is not asserted by this status'] = True
    from openpilot.starpilot.flm.fullrate_collector import ControlEvidence
    from openpilot.starpilot.flm.offroad_surface import current_revision

    control = value.get('actual_control')
    applied = False
    if (
      type(control) is ControlEvidence
      and value.get('enabled') is True
      and control.valid
      and control.enabled
      and control.active
      and not (control.manual or control.override or control.fault or control.limited or control.saturated)
      and 0 < control.control_ns <= now <= control.control_ns + 100_000_000
      and current_revision(control.route_effect_revision)
      and len(control.route_configuration_scope) == 64
      and not control.route_configuration_scope.strip('0123456789abcdef')
    ):
      try:
        actual = route_values(dict(control.route_applied_coordinates))
        applied = (
          tuple(actual.items()) == control.route_applied_coordinates
          and value.get('actual_control_ns') == control.control_ns
          and tuple(value.get('actual_coordinates', ())) == control.route_applied_coordinates
        )
      except (TypeError, ValueError, OverflowError):
        pass
    current = {
      'enabled': value.get('enabled'),
      'status': value['status'],
      'reason': value['reason'],
      'progress': {'samples': count('recorded_tracking'), 'blocks': count('qualified_whole_windows'), 'requiredBlocks': 6},
      'fit': None,
      'application': {'applied': applied, 'reason': 'actual_route_stage_observed' if applied else 'saved_configuration_is_not_current_application'},
      'details': details,
    }
    report = {'version': 1, 'observedMonoTime': now, 'vehicle': value.get('vehicle', ''), 'session': 'parked-route-v1', 'current': current, 'history': []}
    raw = json.dumps(report, allow_nan=False, separators=(',', ':')).encode()
    if not _report_bounded(report) or len(raw) > READ_MAX_BYTES:
      return
    temporary = None
    try:
      fd, temporary = tempfile.mkstemp(prefix='.flm-offroad-', dir=self.path.parent)
      with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
      os.replace(temporary, self.path)
    except OSError:
      pass  # Diagnostics cannot provide authority or interrupt Controls.
    finally:
      if temporary is not None:
        Path(temporary).unlink(missing_ok=True)


def parked_blocker(sm, params, *, stopped=False, now=None, powered_offroad=None):
  """Same fresh parked physical-state checks as the existing bench supervisor.

  Offroad analysis needs current status, not the nominal publication cadence.
  Do not rewrite freq_ok or use this predicate for current Controls authority.
  """
  services = ('deviceState', 'pandaStates', 'peripheralState')
  if stopped:
    return 'waiting_for_shutdown_to_finish'
  if not params.get_bool('IsOffroad'):
    return 'waiting_for_vehicle_offroad'
  if params.get_bool('IsEngaged'):
    return 'waiting_for_controls_to_disengage'
  for service in services:
    if not (sm.seen[service] and sm.alive[service] and sm.valid[service]):
      return 'waiting_for_valid_' + service
  if now is None:
    now = time.monotonic()
  for service in services:
    if not 0 <= now - sm.recv_time[service] <= 2.0:
      return 'waiting_for_fresh_' + service
  pandas = sm['pandaStates']
  if sm['deviceState'].started:
    return 'waiting_for_vehicle_to_switch_off'
  if not pandas:
    return 'waiting_for_connected_panda_status'
  if any(p.ignitionLine or p.ignitionCan for p in pandas) and not (
    powered_offroad is not None and all(str(getattr(p, 'safetyModel', '')) == 'noOutput' for p in pandas) and powered_offroad()
  ):
    return 'waiting_for_ignition_off'
  if any(p.controlsAllowed for p in pandas):
    return 'waiting_for_panda_controls_to_disarm'
  if any(p.faults for p in pandas):
    return 'waiting_for_panda_fault_to_clear'
  return None


def parked_status(sm, params, *, stopped=False, now=None):
  return parked_blocker(sm, params, stopped=stopped, now=now) is None


def wait_for_parked(sm, params, *, stopped=lambda: False, clock=time.monotonic, powered_offroad=None,
                    recover_device_state=False, on_refusal=None):
  """Refresh a lapped subscriber before resuming analysis; never use stale permission."""
  started = None
  wait = 0.75
  timeout = 0
  while True:
    sm.update(timeout)
    now = clock()
    reason = parked_blocker(sm, params, stopped=stopped(), now=now, powered_offroad=powered_offroad)
    if reason is None:
      return True
    if started is None:
      started = now
    # A late or temporarily invalid device report can overlap another stale feed.
    # Once recovery starts, keep its original deadline and recheck every parked gate.
    if recover_device_state and reason in ('waiting_for_fresh_deviceState', 'waiting_for_valid_deviceState'):
      wait = 2.0
    abort = None
    if stopped():
      abort = 'waiting_for_shutdown_to_finish'
    elif not params.get_bool('IsOffroad'):
      abort = 'waiting_for_vehicle_offroad'
    elif params.get_bool('IsEngaged'):
      abort = 'waiting_for_controls_to_disengage'
    elif sm['deviceState'].started:
      abort = 'waiting_for_vehicle_to_switch_off'
    elif reason == 'waiting_for_ignition_off' or (
      powered_offroad is None and any(p.ignitionLine or p.ignitionCan for p in sm['pandaStates'])
    ):
      abort = 'waiting_for_ignition_off'
    elif any(p.controlsAllowed for p in sm['pandaStates']):
      abort = 'waiting_for_panda_controls_to_disarm'
    elif any(p.faults for p in sm['pandaStates']):
      abort = 'waiting_for_panda_fault_to_clear'
    if abort is not None or now - started >= wait:
      if on_refusal is not None:
        on_refusal(abort or reason, round((now - started) * 1000), abort is None)
      return False
    timeout = 20


def _hardwared_process(sm, now):
  if (getattr(sm, 'seen', {}).get('managerState') and sm.valid['managerState'] and sm.alive['managerState']
      and 0 <= now - sm.recv_time['managerState'] <= 2.0
      and 0 < sm.logMonoTime['managerState'] and 0 <= now - sm.logMonoTime['managerState'] / 1e9 <= 2.0):
    return next((process for process in sm['managerState'].processes if process.name == 'hardwared'), None)
  return None


def _device_status_snapshot(sm, hardwared_pid, progress, *, now=None):
  """Keep relative ages and process state only, once per interrupted attempt."""
  now = time.monotonic() if now is None else now
  counts = {}
  for service, key in (('deviceState', 'device_state'), ('pandaStates', 'panda_states'),
                       ('peripheralState', 'peripheral_state'), ('managerState', 'manager_state')):
    receipt = sm.recv_time.get(service, 0.0)
    if sm.seen.get(service) and 0 < receipt <= now:
      counts[key + '_receive_age_ms'] = round((now - receipt) * 1000)
  if sm.seen.get('deviceState'):
    counts['device_state_valid'] = int(sm.valid['deviceState'])
    counts['device_state_alive'] = int(sm.alive['deviceState'])
    stamp = sm.logMonoTime['deviceState'] / 1e9  # hardwared uses CLOCK_MONOTONIC.
    received = sm.recv_time['deviceState']
    if 0 < stamp <= now:
      counts['device_state_message_age_ms'] = round((now - stamp) * 1000)
    if 0 < stamp <= received <= now:
      counts['device_state_age_at_receipt_ms'] = round((received - stamp) * 1000)
  process = _hardwared_process(sm, now)
  if process is not None:
    counts['hardwared_running'] = int(process.running)
    if process.running and process.pid > 0 and hardwared_pid is not None:
      counts['hardwared_pid_changed'] = int(process.pid != hardwared_pid)
  if progress is not None:
    completed, total = progress.get('completed'), progress.get('total')
    if type(completed) is int and type(total) is int and 0 <= completed <= total <= 180 and total > 0:
      counts.update(original_segments_reviewed=completed, original_segments_available=total)
  return counts


def run_parked_analysis(worker, report, *, permission_loss=lambda: None):
  """Advance promptly only after an unreadable input was durably skipped."""
  from openpilot.starpilot.flm.offroad_route import RouteInputError

  try:
    report.set(worker.run_once())
  except (ValueError, OSError, RuntimeError) as error:
    if (blocker := permission_loss()) is not None:
      reason, counts = blocker
      failure = {'status': 'unavailable', 'reason': reason}
      if counts:
        report.set(failure, diagnostic_value={**failure, 'analysis_counts': counts})
      else:
        report.set(failure)
      return False
    if isinstance(error, RouteInputError):
      cloudlog.warning(
        'FLM skipped unreadable drive %s: %s; continuing with other drives',
        error.route_id or 'last local recording', str(error)[:300],
      )
    else:
      traceback.print_exc()
    try:
      failure = worker.record_failure(error)
    except (ValueError, OSError, RuntimeError) as checkpoint_error:
      traceback.print_exc()
      failure = {'status': 'unavailable', 'reason': f'Could not record route failure: {checkpoint_error}'[:300]}
    report.set(failure if failure is not None else {'status': 'unavailable', 'reason': str(error)[:300]})
    return isinstance(error, RouteInputError) and type(failure) is dict and failure.get('route_skipped') is True
  return False


def _run():
  from openpilot.common.hardware.hw import Paths
  from openpilot.starpilot.drive_state.evidence import PhysicalSource
  from openpilot.starpilot.drive_state.owner import DriveStateOwner, Mode
  from openpilot.starpilot.flm.offroad_cache import directory_for_params
  from openpilot.starpilot.flm.diagnostic_state import ACTIVE, DiagnosticState
  from openpilot.starpilot.storage import starpilot_storage_root

  params = Params()
  stopped = False

  def stop(signum, frame):
    nonlocal stopped
    stopped = True

  previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
  sm = None
  restart = False
  report = StatusReport()
  try:
    report.diagnostics = DiagnosticState(params)
    from openpilot.starpilot.flm.offroad_source import record_drive

    sm = messaging.SubMaster(['deviceState', 'pandaStates', 'peripheralState', 'managerState'])
    drive_state = DriveStateOwner(params, starpilot_storage_root() / 'drive-state')
    physical = PhysicalSource(sm)

    def powered_offroad():
      return drive_state.snapshot().mode is Mode.OFFROAD and physical.update_ready(params.get_bool('IsOffroad'))

    def parked():
      return wait_for_parked(sm, params, stopped=lambda: stopped, powered_offroad=powered_offroad)

    def blocker():
      return parked_blocker(sm, params, stopped=stopped, powered_offroad=powered_offroad) or 'waiting_for_parked_permission'

    interrupted = None
    hardwared_pid = None

    def record_refusal(reason, wait_ms, timed_out):
      nonlocal interrupted
      if interrupted is not None:
        return
      counts = _device_status_snapshot(sm, hardwared_pid, report.current.get('analysis_progress'))
      counts.update(parked_wait_ms=wait_ms, parked_wait_timed_out=int(timed_out))
      if reason in ('waiting_for_fresh_deviceState', 'waiting_for_valid_deviceState'):
        counts['parked_interrupted_wall_ns'] = time.time_ns()
      interrupted = reason, counts

    def permitted():
      allowed = wait_for_parked(sm, params, stopped=lambda: stopped, powered_offroad=powered_offroad,
                                recover_device_state=True, on_refusal=record_refusal)
      report.publish()
      return allowed

    def last_blocker():
      return interrupted

    def on_progress(progress):
      reason = {'verifying': 'verifying_recorded_drive', 'checking': 'checking_recorded_steering_recommendations'}.get(
        progress['phase'], 'analyzing_last_completed_drive')
      report.analyzing({'status': 'fitting', 'reason': reason, 'analysis_progress': progress})
      report.publish()

    cache = directory_for_params(params)
    worker = None
    next_analysis = 0.0
    while not stopped:
      if not params.get_bool('IsOffroad'):
        if worker is not None:
          restart = True
          break
        report.set({'enabled': True, 'status': 'collecting', 'reason': 'recording_for_offroad_analysis'})
        record_drive(
          params,
          stopped=lambda: stopped,
          on_status=lambda enabled, actual, withdrawn: (
            report.set(
              {
                'enabled': enabled,
                'status': 'collecting',
                'reason': 'quality_guard_returned_to_prior_map' if withdrawn else 'recording_for_offroad_analysis',
                'actual_control': actual,
                'actual_coordinates': None if actual is None else actual.route_applied_coordinates,
                'actual_control_ns': 0 if actual is None else actual.control_ns,
              }
            ),
            report.publish(),
          ),
        )
      elif not parked():
        if worker is not None:
          worker.invalidate_parked_idle()
        if not stopped and params.get_bool('IsOffroad'):
          reason = blocker()
          if report.current.get('reason') != reason:
            report.set({'status': 'collecting', 'reason': reason})
      elif time.monotonic() >= next_analysis:
        if worker is None:
          report.analyzing({'status': 'fitting', 'reason': 'loading_parked_analysis'})
          report.publish()
          from openpilot.starpilot.flm.offroad_worker import OffroadWorker
          from openpilot.starpilot.flm.segment_review import run_pending

          worker = OffroadWorker(
            params,
            Paths.log_root(),
            cache,
            permitted=permitted,
            on_analysis=lambda: report.analyzing({'status': 'fitting', 'reason': 'analyzing_last_completed_drive'}),
            on_progress=on_progress,
            on_assessment=lambda a: report.analyzing(
              {
                'status': 'fitting',
                'reason': 'checking_recorded_steering_recommendations',
                'completed_route': a.receipt.route_id,
                'vehicle': str(a.cp.carFingerprint),
                'analysis_counts': dict(a.counts),
                'recorded_tracking': a.recorded_tracking,
              }
            ),
            on_recommendations=lambda value: report.analyzing({**value, 'reason': 'checking_recorded_steering_recommendations'}),
          )
          report.restore(worker.cache)
        interrupted = None
        hardwared = _hardwared_process(sm, time.monotonic())
        hardwared_pid = hardwared.pid if hardwared is not None and hardwared.running and hardwared.pid > 0 else None
        try:
          run_pending(worker)
        except (OSError, ValueError, RuntimeError):
          cloudlog.exception('Could not complete manual FLM segment review')
        interrupted = None
        skipped = worker.parked_analysis_due() and run_parked_analysis(worker, report, permission_loss=last_blocker)
        next_analysis = time.monotonic() + (0.0 if skipped else 10.0)
      report.publish()
      if not stopped:
        time.sleep(0.05)
  except Exception as error:
    report.set({'status': 'unavailable', 'reason': f'{type(error).__name__}: {error}'[:300]})
    report.publish()
    raise
  finally:
    diagnostics = getattr(report, 'diagnostics', None)
    if diagnostics is not None and diagnostics.state['current'] is not None and diagnostics.state['current']['stage'] in ACTIVE:
      diagnostics.observe({'status': 'unavailable', 'reason': 'analysis_interrupted_by_shutdown'})
    try:
      if sm is not None:
        for sock in sm.sock.values():
          close = getattr(sock, 'close', None)
          if close is not None:
            close()
    finally:
      for sig, handler in previous.items():
        signal.signal(sig, handler)
  return restart and not stopped


_CLEAN_IMAGE = '--flm-clean-image'


def _clean_image():
  # Release both the manager's inherited heap and every parked allocation.
  # Reuse its launcher to retain crash/logging setup and the tracked PID.
  code = "from openpilot.system.manager.process import launcher; launcher('openpilot.starpilot.flm.offroad_daemon', 'steerlearnerd')"
  # Queued msgq wakeups can target the same PID until the new image opens its first socket.
  previous = signal.signal(signal.SIGUSR2, signal.SIG_IGN)
  try:
    os.execv(sys.executable, [sys.executable, '-c', code, _CLEAN_IMAGE])
  finally:
    signal.signal(signal.SIGUSR2, previous)


def main():
  if sys.argv[-1:] != [_CLEAN_IMAGE]:
    _clean_image()
    return
  if _run():
    _clean_image()


if __name__ == '__main__':
  main()
