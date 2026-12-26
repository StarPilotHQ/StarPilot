"""Provisional review of intact segments; no repair, completion or auto-save."""

from pathlib import Path
import hashlib
import json
import os
import time

from openpilot.starpilot.flm.log_decode import decode_full_rlog_segment, LogDecodeError, LogDecodeCancelled
from openpilot.starpilot.flm.offroad_route import (
  completion_clock_valid, LOCAL_ID, MAX_SEGMENTS, MAX_TOTAL_BYTES, MAX_ANALYSIS_SECONDS, RETAIN, PartialRouteReceipt,
  RouteInputError, RouteInputCancelled, route_reader, source_revisions, _reading_progress,
)
from openpilot.starpilot.galaxy.drive_analysis import _route_names, _closed_source, _Incomplete
from openpilot.starpilot.galaxy.drive_history import _segment_files, DIR_FLAGS, SEGMENT_NAME, MAX_ROOT_ENTRIES

MAX_LONG_REVIEW_SEGMENTS = 32


def partial_inventory(root, route_id, *, permitted, selected_segment=None):
  if type(route_id) is not str or not LOCAL_ID.fullmatch(route_id):
    raise RouteInputError(route_id, 'Original local partial recording required')
  if selected_segment is not None:
    if type(selected_segment) is not int or not 0 <= selected_segment < MAX_ROOT_ENTRIES:
      raise ValueError('Choose one recording segment')
    name = f'{route_id}--{selected_segment}'
    fd = os.open(root, DIR_FLAGS)
    try:
      files, unavailable, _, _ = _segment_files(fd, name)
    finally:
      os.close(fd)
    if unavailable or not files or not files.get('rlog'):
      raise ValueError('The selected segment has no closed full log')
    return {'routeId': route_id, 'segmentCount': 1, 'selectedSegment': selected_segment,
            'segments': [{'number': selected_segment, 'segmentName': name, 'files': files, 'unavailable': False}]}
  names = _route_names(Path(root), route_id, permitted)
  numbers = {}
  for name in names:
    match = SEGMENT_NAME.fullmatch(name)
    assert match is not None
    number = int(match.group('number'))
    if number >= MAX_ROOT_ENTRIES:
      raise RouteInputError(route_id, 'Partial recording exceeds the inventory bound')
    if number in numbers:
      raise RouteInputError(route_id, 'Duplicate original segment number')
    numbers[number] = name
  if not numbers:
    raise RouteInputError(route_id, 'No original segments available')
  rows = []
  fd = os.open(root, DIR_FLAGS)
  try:
    for number in range(max(numbers) + 1):
      if not permitted():
        raise RouteInputCancelled('Partial review cancelled')
      name = numbers.get(number)
      files, unavailable, _, _ = _segment_files(fd, name) if name is not None else (None, True, None, None)
      rows.append({'number': number, 'segmentName': name, 'files': files or {},
                   'unavailable': unavailable or files is None or files.get('rlog') is not True})
  finally:
    os.close(fd)
  return {'routeId': route_id, 'segmentCount': len(rows), 'segments': rows}


@route_reader
def walk_partial_route(root, route, *, permitted, consume, on_progress=None, on_segment=None):
  from openpilot.starpilot.flm.runtime_adapter_registry import car_params_digest
  from openpilot.starpilot.flm.offroad_evidence import torque_vehicle

  route_id = route['routeId']
  selected_segment = route.get('selectedSegment')
  if partial_inventory(root, route_id, permitted=permitted, selected_segment=selected_segment) != route:
    raise ValueError('Partial inventory changed')
  before = source_revisions(root, route)
  started = time.monotonic()
  receipts, decoded, omitted, contexts, seen = [], [], [], set(), set()
  cp_hash, first, last, wall, total = None, None, 0, 0, 0
  available = [row['number'] for row in route['segments'] if not row['unavailable']]
  selected = set(available)
  if len(route['segments']) > MAX_SEGMENTS and len(available) > MAX_LONG_REVIEW_SEGMENTS:
    selected = {available[i * (len(available) - 1) // (MAX_LONG_REVIEW_SEGMENTS - 1)] for i in range(MAX_LONG_REVIEW_SEGMENTS)}
  byte_bound = False
  route_ended = False

  def allowed():
    return permitted() and time.monotonic() - started <= MAX_ANALYSIS_SECONDS

  _reading_progress(on_progress, 'reading', 0, len(route['segments']))
  for segment in route['segments']:
    number, name = segment['number'], segment['segmentName']
    receipts.append((name or '', '', 0))
    if not allowed():
      raise RouteInputCancelled('Partial review cancelled')
    if segment['unavailable']:
      omitted.append((number, 'Segment is open, missing or unavailable'))
      continue
    if number not in selected or byte_bound:
      omitted.append((number, 'Outside the bounded partial-drive review'))
      continue
    try:
      with _closed_source(root, name, segment['files'], allowed, prefer_rlog=True) as (raw, codec, current, _):
        if total + len(raw) > MAX_TOTAL_BYTES:
          byte_bound = True
          omitted.append((number, 'Partial input byte bound reached'))
          continue
        total += len(raw)
        receipts[-1] = (name, hashlib.sha256(raw).hexdigest(), len(raw))
        if receipts[-1][1] in seen:
          omitted.append((number, 'Original segment bytes already reviewed'))
          continue
        events = decode_full_rlog_segment(raw, codec, cancelled=lambda: not allowed(), retain=RETAIN)
        previous_clock = None
        cp, start, end, clock, endings = None, None, 0, None, []
        for event in events:
          kind, stamp = event.which(), int(event.logMonoTime)
          if kind == 'carParams':
            if not torque_vehicle(event.carParams):
              raise RouteInputError(route_id, 'Non-torque partial vehicle')
            actual = car_params_digest(event.carParams)
            if cp is not None and cp != actual or cp_hash is not None and cp_hash != actual:
              raise RouteInputError(route_id, 'Original partial vehicle changed')
            cp = actual
          elif kind == 'clocks' and event.valid and int(event.clocks.wallTimeNanos) > 946684800_000_000_000:
            previous_clock, clock = clock, (stamp, int(event.clocks.wallTimeNanos))
          elif kind == 'sentinel' and str(event.sentinel.type) in ('endOfSegment', 'endOfRoute'):
            endings.append(str(event.sentinel.type))
          if kind not in ('initData', 'carParams', 'sentinel') and stamp > 0:
            start = stamp if start is None else min(start, stamp)
            end = max(end, stamp)
        if selected_segment is None and 'endOfRoute' in endings and number != len(route['segments']) - 1:
          raise RouteInputError(route_id, 'Route ended before its final original segment')
        if cp is None or start is None or start >= end or len(endings) != 1 or clock is None or not completion_clock_valid(end, clock, previous_clock):
          raise LogDecodeError('Segment has no complete identity, closing record or clock')
        if not current() or not allowed():
          raise RouteInputCancelled('Partial source changed or review cancelled')
        route_ended |= 'endOfRoute' in endings
        cp_hash = cp
        consume(number, events)
        if on_segment is not None:
          on_segment(events)
        for event in events:
          if event.which() == 'starpilotLateralState' and event.valid and event.starpilotLateralState.learningEvidence.version == 1:
            evidence = event.starpilotLateralState.learningEvidence
            contexts.add((str(evidence.controllerMode), str(evidence.controllerRevision), str(evidence.baselineRevision)))
        decoded.append(number)
        _reading_progress(on_progress, 'reading', len(decoded), len(route['segments']))
        seen.add(receipts[-1][1])
        first = start if first is None else min(first, start)
        last, wall = max(last, end), max(wall, clock[1])
    except (LogDecodeCancelled, RouteInputCancelled, RouteInputError):
      raise
    except (LogDecodeError, _Incomplete, OSError) as error:
      omitted.append((number, str(error)[:160]))
  if not decoded or cp_hash is None or first is None or (selected_segment is None and route_ended and not omitted):
    raise ValueError(omitted[0][1] if selected_segment is not None and omitted else
                     'No independently closed partial segments, or complete input must be retried')
  _reading_progress(on_progress, 'verifying', len(decoded), len(route['segments']))
  if (source_revisions(root, route) != before
      or partial_inventory(root, route_id, permitted=allowed, selected_segment=selected_segment) != route or not allowed()):
    raise RouteInputCancelled('Partial recording changed before review completed')
  digest = hashlib.sha256(json.dumps((route_id, receipts, omitted), separators=(',', ':')).encode()).hexdigest()
  return PartialRouteReceipt(route_id, digest, tuple(receipts), cp_hash, first, last, 0, tuple(sorted(contexts)), tuple(decoded), tuple(omitted), wall)


def analyze_partial(root, route_id, previous, *, permitted, on_progress=None, selected_segment=None, on_segment=None):
  from functools import partial

  from openpilot.starpilot.flm.offroad_processor import collect_route_inputs, _assess_inputs

  route = partial_inventory(root, route_id, permitted=permitted, selected_segment=selected_segment)
  before = source_revisions(root, route) if selected_segment is not None else None
  inputs = collect_route_inputs(root, route, permitted=permitted, walker=partial(walk_partial_route, on_segment=on_segment),
                                isolate_segments=True, on_progress=on_progress)
  _reading_progress(on_progress, 'checking', inputs.counts['original_segments_reviewed'], len(inputs.receipt.segments))
  inputs.counts.update(evidence_drives=0, evidence_windows=0, history_skipped_partial=1)
  assessment = _assess_inputs(route, inputs, previous, permitted=permitted)
  if before is not None and (source_revisions(root, route) != before or not permitted()):
    raise RouteInputCancelled('Selected segment changed before review completed')
  return assessment
