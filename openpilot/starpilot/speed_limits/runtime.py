"""One plannerd-owned SLC lifecycle over real, typed replayable observations."""

import math
import uuid
from dataclasses import dataclass, replace

from opendbc.car.tesla.speed_sync import selected as tesla_set_speed_selected
import openpilot.cereal.messaging as messaging
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.car.cruise import V_CRUISE_MIN, V_CRUISE_MAX
from openpilot.starpilot.aol.runtime import current_axis
from openpilot.starpilot.controllers.wheel_actions import LIFETIME_NS as WHEEL_ACTION_MAX_AGE_NS
from openpilot.starpilot.speed_limits import acceptance as acc
from openpilot.starpilot.speed_limits import action_arbitration as arb
from openpilot.starpilot.speed_limits import composition as comp
from openpilot.starpilot.speed_limits import overrides as ov
from openpilot.starpilot.speed_limits import selection as sel
from openpilot.starpilot.speed_limits import speed_domain as sd
from openpilot.starpilot.speed_limits.runtime_settings import ADVANCE_SECONDS, Settings
from openpilot.starpilot.speed_limits.map_observation import MapSource, copy_frame
from openpilot.starpilot.speed_limits.advance import Advance
from openpilot.starpilot.speed_limits.vision.observation import clock_pair_ns, vision_observation


def _fresh(sm, service: str, now_ns: int) -> bool:
  timestamp = sm.logMonoTime.get(service, 0)
  frequency = SERVICE_LIST[service].frequency
  # SubMaster uses ten expected periods for its alive check. Apply the same
  # transport window to replay timestamps, which may be held across frames.
  max_age_ns = int(10e9 / frequency) if frequency > 0 else 0
  return (bool(sm.valid.get(service, False)) and bool(sm.alive.get(service, False)) and
          0 < timestamp <= now_ns and now_ns - timestamp <= max_age_ns)


def _paired_card_frame(sm, source_log_ns: int, now_ns: int, *, max_skew_service: str) -> bool:
  """Accept a card event preceding the latest CarState by at most two producer ticks."""
  car_log_ns = int(sm.logMonoTime.get('carState', 0))
  max_skew_ns = int(2e9 / SERVICE_LIST[max_skew_service].frequency)
  return (_fresh(sm, 'carState', now_ns) and 0 < source_log_ns <= car_log_ns <= now_ns and
          car_log_ns - source_log_ns <= max_skew_ns)


def dashboard_observation(evidence, *, car_fingerprint: str, session_id: str, now_ns: int) -> acc.Observation:
  """Project an OEM TSR observation; schema default zero is never absence."""
  status = str(evidence.status)
  timestamp, expiry = int(evidence.observedMonoTime), int(evidence.validUntilMonoTime)
  if status == "unknown" or timestamp <= 0:
    return acc.Observation(acc.ObservationKind.UNKNOWN)
  if timestamp > now_ns or expiry <= timestamp or now_ns > expiry:
    return acc.Observation(acc.ObservationKind.STALE)
  if status == "stale":
    return acc.Observation(acc.ObservationKind.STALE)
  if status == "absent":
    return acc.Observation(acc.ObservationKind.ABSENT)
  if status != "valid" or not acc.number(evidence.speedMps, positive=True) or int(evidence.episode) <= 0:
    return acc.Observation(acc.ObservationKind.UNKNOWN)
  producer_session = str(evidence.producerSessionId)
  if not producer_session:
    return acc.Observation(acc.ObservationKind.UNKNOWN)
  identity = acc.ObservationIdentity(acc.IdentityKind.PRODUCER_EPISODE,
                                     value=f"{session_id}:{producer_session}:{car_fingerprint}:{int(evidence.episode)}")
  return acc.Observation(acc.ObservationKind.VALID,
                         acc.Candidate(sel.Source.DASHBOARD.value, identity, float(evidence.speedMps)))


def _authority(CP, sm, host_long: bool, lateral: bool, *, long_enabled: bool) -> acc.Authority:
  car_state = sm["carState"]
  stock = not bool(CP.openpilotLongitudinalControl) and bool(car_state.cruiseState.enabled)
  if bool(CP.openpilotLongitudinalControl) and (host_long or long_enabled):
    return acc.Authority(acc.Mode.COMBINED if lateral else acc.Mode.LONGITUDINAL_ONLY,
                         acc.LongitudinalOwner.SYSTEM, lateral, host_long, False, False)
  if stock:
    return acc.Authority(acc.Mode.LATERAL_ONLY if lateral else acc.Mode.OFF,
                         acc.LongitudinalOwner.STOCK, lateral, False, True, False)
  return acc.Authority(acc.Mode.LATERAL_ONLY if lateral else acc.Mode.OFF,
                       acc.LongitudinalOwner.NONE, lateral, False, False, not lateral)


@dataclass(frozen=True)
class Action:
  session_id: str
  sequence_id: int
  decision_id: int
  presentation_id: int
  kind: str
  observed_ns: int | None = None
  wheel_observed_ns: int = 0


@dataclass(frozen=True)
class CruiseEvent:
  event_id: int
  observed_ns: int
  previous_mps: float
  selected_mps: float
  button: str
  producer_session: str = 'replay-card'
  car_state_log_ns: int = 0
  kind: str = 'driverChange'
  session_id: str = ''
  decision_id: int = 0
  presentation_id: int = 0
  command_id: int = 0
  wheel_override_since_ns: int = 0
  long_press: bool = False


@dataclass(frozen=True)
class Output:
  result: comp.Result
  message: object
  action_result: arb.Result | None = None
  command: object | None = None  # Tesla set-speed rule: an slcCruiseCommand for card


class Runtime:
  """Own a unique drive session, action ledger and current-frame UI receipt."""

  def __init__(self, settings: Settings, *, session_id: str | None = None, vision_enabled: bool = False,
               vision_control_qualified: bool = False, vision_display_qualified: bool = False, is_metric: bool = False,
               previous_limit: acc.AcceptedLimit | None = None):
    if type(is_metric) is not bool:
      raise ValueError('SLC display units must be Boolean')
    self.settings = settings
    self.is_metric = is_metric
    self.vision_enabled = vision_enabled
    # Exact saved Vision opt-in may grant control; source identity and current
    # driver confirmation remain independent requirements for each episode.
    self.vision_control_qualified = vision_enabled and vision_control_qualified
    self.vision_display_qualified = bool(vision_enabled and vision_display_qualified and settings.display and not settings.enabled)
    # Tesla set-speed rule (see step): SLC writes SET through card. A reset keeps this deadline, because the
    # previous session's command may still be in flight.
    self.set_speed_rule = False
    self.set_speed_after_ns = 0
    self._start_session(session_id or uuid.uuid4().hex, previous_limit)

  def reset(self) -> None:
    self._start_session(uuid.uuid4().hex, self.history_limit)

  def _start_session(self, session_id: str, previous_limit: acc.AcceptedLimit | None) -> None:
    """Every per-drive field. Settings and Vision qualification deliberately survive a reset."""
    self.session_id = session_id
    try:
      self.state = comp.new_session(session_id, previous_limit)
    except ValueError:
      self.state = comp.new_session(session_id)
    self.history_limit = self.state.acceptance.accepted
    self.ledger = arb.new_ledger(session_id)
    self.map_source = MapSource()
    self.advance = Advance()
    self._seen: dict[sel.Source, float] = {}
    self._offered: sel.Source | None = None
    self.vision_diagnostic = acc.Observation(acc.ObservationKind.UNKNOWN)
    self._last_vision_producer = ''
    self._last_vision_frame = 0
    self._last_vision_eof_boot = 0
    self._last_vision_episode = 0
    self.last_ui_sequence = -1
    self.last_cruise_event = -1
    self.last_cruise_producer: str | None = None
    self.last_received: acc.Candidate | None = None
    self.current_presentation: acc.Presentation | None = None
    self._ui_receipt = None
    self._ego_delta_key: tuple[str, str] | None = None
    self._ego_delta_mps = 0.0
    self._ego_sample_ns = 0
    # Tesla set-speed rule: the one command card is asked to apply, and what became of it.
    self.last_command_id = 0
    self.command_status = ''
    self.command_interrupted = False
    self.command_issued_ns = 0
    self.command_expiry_ns = 0
    self.command_expected_mps = 0.0
    self.command_target_mps = 0.0
    self.command_card_producer = ''
    self.commanded_acceptance: acc.AcceptedLimit | None = None

  def update_offsets(self, offsets: sd.OffsetSchedule, *, is_metric: bool | None = None) -> None:
    if is_metric is not None:
      if type(is_metric) is not bool:
        raise ValueError('SLC display units must be Boolean')
      self.is_metric = is_metric
    if offsets != self.settings.offsets:
      # A new offset is a new SET target for the same accepted limit; display units alone are not.
      self.command_status = ''
      self.command_interrupted = False
      self.commanded_acceptance = None
    self.settings = replace(self.settings, offsets=offsets)
    # Renew actions for new offsets/units without forgetting driver choices.
    acceptance = replace(self.state.acceptance, observation=acc.Observation(acc.ObservationKind.UNKNOWN),
                         pending=None, presentation=None, timer_running=False)
    self.current_presentation = None
    self.state = replace(self.state, acceptance=acceptance, wheel_override_since_ns=0)
    self._ui_receipt = None

  def update_advance(self, higher_seconds: int, lower_seconds: int) -> None:
    if any(type(seconds) is not int or seconds not in ADVANCE_SECONDS for seconds in (higher_seconds, lower_seconds)):
      raise ValueError('invalid SLC advance time')
    self.settings = replace(self.settings, advance_higher_seconds=higher_seconds, advance_lower_seconds=lower_seconds)
    encounter, pending = self.advance.encounter, self.state.acceptance.pending
    if encounter is not None and (higher_seconds if encounter.speed_mps > encounter.from_mps else lower_seconds) == 0:
      if (not encounter.crossed and pending is not None and
          pending.candidate.source == 'map' and pending.candidate.speed_mps == encounter.speed_mps):
        self.state = replace(self.state, acceptance=replace(self.state.acceptance,
          observation=acc.Observation(acc.ObservationKind.UNKNOWN), pending=None, presentation=None, timer_running=False))
      self.advance.disable()

  def _event_current(self, event: CruiseEvent, sm, now_ns: int) -> bool:
    return (bool(event.producer_session) and 0 < event.observed_ns <= now_ns and
            now_ns - event.observed_ns <= int(2e9 / SERVICE_LIST['modelV2'].frequency) and
            _paired_card_frame(sm, event.car_state_log_ns, now_ns, max_skew_service='modelV2') and
            (event.producer_session != self.last_cruise_producer or event.event_id > self.last_cruise_event))

  def _mark_event(self, event: CruiseEvent) -> None:
    if event.producer_session != self.last_cruise_producer:
      self.last_cruise_producer = event.producer_session
      self.last_cruise_event = -1
    self.last_cruise_event = event.event_id

  def _cruise(self, event: CruiseEvent | None, sm, now_ns: int) -> arb.Result | None:
    if (event is None or event.kind != 'driverChange' or not self._event_current(event, sm, now_ns) or
        event.button not in ('accel', 'decel') or not acc.number(event.previous_mps, positive=True) or
        not acc.number(event.selected_mps, positive=True) or event.previous_mps == event.selected_mps or
        abs(float(sm['carState'].vCruise) / 3.6 - event.selected_mps) > 0.1):
      return None
    self._mark_event(event)
    action_id = self.ledger.last_action_id + 1
    context_id = 'driver-set'
    if self.set_speed_rule and self.state.override is not None:
      # A SET change older than the current override context answers an earlier limit.
      context = self.state.override.context
      if context is not None and context.issued_at_ns > event.observed_ns:
        return None
      context_id = context.context_id if context is not None else 'no-slc-context'
    begun = arb.step(self.ledger, arb.BeginAction(self.session_id, action_id, arb.Origin.DRIVER_CRUISE, context_id), now_ns=now_ns)
    self.ledger = begun.state
    if begun.errors or begun.status != 'begun':
      return None
    resolved = arb.step(self.ledger, arb.ResolveAction(self.session_id, action_id, arb.Disposition.DRIVER_INTENT), now_ns=now_ns)
    self.ledger = resolved.state
    if resolved.errors:
      return None
    # Card serializes the event's m/s as Float32, while carState carries kph.
    # The guard above already binds them within transport precision. Classify
    # in the exact current selected-speed coordinate used by the reducer.
    classified = arb.step(self.ledger, arb.CruiseChange(self.session_id, self.ledger.last_effect_id + 1, action_id,
                                                         event.previous_mps, float(sm['carState'].vCruise) / 3.6), now_ns=now_ns)
    self.ledger = classified.state
    completed = arb.step(self.ledger, arb.CompleteAction(self.session_id, action_id), now_ns=now_ns)
    self.ledger = completed.state
    return classified if not classified.errors and classified.change is not None else None

  def _physical_action(self, event: CruiseEvent, sm, now_ns: int) -> tuple[acc.DriverAction | None, acc.AdoptRequest | None, int | None]:
    if (event.kind not in ('confirmationAccept', 'confirmationReject', 'engagementAdopt') or
        not self._event_current(event, sm, now_ns)):
      return None, None, None
    self._mark_event(event)
    engagement = event.kind == 'engagementAdopt'
    pending = self.state.acceptance.pending
    shown = self.state.acceptance.presentation
    if shown is None and engagement:
      shown = self.current_presentation
    if (event.session_id != self.session_id or shown is None or
        event.producer_session != str(sm['slcDashboardObservation'].producerSessionId) or
        event.presentation_id != shown.presentation_id or
        event.button != ('accel' if event.kind == 'confirmationAccept' else 'decel')):
      return None, None, None
    if engagement:
      context = f'presentation:{shown.presentation_id}'
      if (event.command_id != 0 or not acc.number(event.selected_mps, positive=True) or
          not acc.number(float(sm['carState'].vCruise), positive=True) or
          abs(float(sm['carState'].vCruise) / 3.6 - event.selected_mps) > 0.1):
        return None, None, None
    elif pending is None or event.decision_id != pending.decision_id or pending.candidate != shown.candidate:
      return None, None, None
    else:
      context = f'pending:{pending.decision_id}'
    action_id = self.ledger.last_action_id + 1
    begun = arb.step(self.ledger, arb.BeginAction(self.session_id, action_id, arb.Origin.DRIVER_CRUISE, context), now_ns=now_ns)
    self.ledger = begun.state
    if begun.errors or begun.status != 'begun':
      return None, None, None
    if engagement:
      return None, acc.AdoptRequest(self.session_id, action_id, shown.presentation_id, shown.candidate), action_id
    assert pending is not None
    kind = acc.ActionKind.ACCEPT if event.kind == 'confirmationAccept' else acc.ActionKind.REJECT
    return acc.DriverAction(self.session_id, action_id, pending.decision_id, kind, event.observed_ns), None, action_id

  def _command_receipt(self, event: CruiseEvent, sm, now_ns: int) -> None:
    """Card's answer to the command this session issued; anything else is ignored."""
    if event.kind not in ('commandApplied', 'commandRejected') or not self._event_current(event, sm, now_ns):
      return
    self._mark_event(event)
    if (event.session_id != self.session_id or event.command_id != self.last_command_id or
        event.producer_session != self.command_card_producer or self.command_status not in ('issued', 'expired') or
        not self.command_issued_ns <= event.observed_ns <= self.command_expiry_ns):
      return
    if event.kind == 'commandRejected':
      self.command_status = 'rejected'
      self.set_speed_after_ns = event.observed_ns
      return
    # Card rounds the target to whole display units, at most half a mph away.
    if (not acc.number(event.previous_mps, positive=True) or abs(event.previous_mps - self.command_expected_mps) > 0.1 or
        not acc.number(event.selected_mps, positive=True) or abs(event.selected_mps - self.command_target_mps) > 0.5):
      return
    self.command_status = 'applied'
    self.set_speed_after_ns = event.observed_ns
    if self.commanded_acceptance == self.state.acceptance.accepted and self.state.override is not None:
      self.state = replace(self.state, override=replace(self.state.override, applied_selected_mps=event.selected_mps))

  def _end_engagement(self) -> None:
    """Tesla set-speed rule: openpilot is disengaged, so the car's SET starts again at the next engagement. The driver's held SET
    and the record of what SLC last wrote belong to the engagement that ended: the next one gets the accepted limit
    plus offset as soon as there is a current reading, even when Maps had no road at the moment of engaging."""
    if self.commanded_acceptance is not None or self.command_status:
      self.commanded_acceptance = None
      self.command_status = ''
      self.command_interrupted = False
    override = self.state.override
    if override is not None and (override.persistent_selected_mps is not None or override.applied_selected_mps is not None):
      self.state = replace(self.state, override=replace(override, persistent_selected_mps=None, applied_selected_mps=None))

  def _set_speed_ready(self, sm) -> bool:
    # Trust SET only once carState is newer than card's answer to the last command (or that command's expiry).
    return int(sm.logMonoTime.get('carState', 0)) > self.set_speed_after_ns

  @property
  def _maps_selected(self) -> bool:
    policy = self.settings.selection
    return sel.Source.MAP in policy.slots or policy.mode is not sel.SelectionMode.ORDERED

  def _observations(self, sm, CP, now_ns: int, now_boot_ns: int | None = None) -> dict[sel.Source, acc.Observation]:
    unknown = acc.Observation(acc.ObservationKind.UNKNOWN)
    values = dict.fromkeys(sel.Source, unknown)
    if (_fresh(sm, "carState", now_ns) and not sm["carState"].canTimeout and
        _fresh(sm, 'slcDashboardObservation', now_ns)):
      evidence = sm['slcDashboardObservation']
      source_log_ns = int(evidence.carStateLogMonoTime)
      if (int(sm.logMonoTime['slcDashboardObservation']) == source_log_ns and
          _paired_card_frame(sm, source_log_ns, now_ns, max_skew_service='carState')):
        values[sel.Source.DASHBOARD] = dashboard_observation(
          evidence, car_fingerprint=str(CP.carFingerprint), session_id=self.session_id, now_ns=now_ns)
    elif sm.logMonoTime.get("carState", 0) or sm.logMonoTime.get('slcDashboardObservation', 0):
      values[sel.Source.DASHBOARD] = acc.Observation(acc.ObservationKind.STALE)
    if self.vision_enabled and _fresh(sm, 'slcVisionObservation', now_ns):
      pair = clock_pair_ns() if now_boot_ns is None else (now_ns, now_boot_ns)
      if pair is not None:
        evidence = sm['slcVisionObservation'].vision
        self.vision_diagnostic = vision_observation(
          evidence, receipt_mono_ns=int(sm.logMonoTime['slcVisionObservation']),
          now_mono_ns=pair[0], now_boot_ns=pair[1], car_fingerprint=str(CP.carFingerprint),
          drive_session=self.session_id)
        if self.vision_diagnostic.kind is acc.ObservationKind.VALID:
          producer = str(evidence.producerSessionId)
          frame_id, eof_boot, episode = int(evidence.frameId), int(evidence.cameraFrameEofBootTime), int(evidence.episode)
          if (producer == self._last_vision_producer and
              (frame_id < self._last_vision_frame or eof_boot < self._last_vision_eof_boot or
               episode < self._last_vision_episode)):
            self.vision_diagnostic = acc.Observation(acc.ObservationKind.STALE)
          else:
            self._last_vision_producer = producer
            self._last_vision_frame = frame_id
            self._last_vision_eof_boot = eof_boot
            self._last_vision_episode = episode
        if self.vision_control_qualified or self.vision_display_qualified:
          values[sel.Source.VISION] = self.vision_diagnostic
      else:
        self.vision_diagnostic = acc.Observation(acc.ObservationKind.STALE)
    elif self.vision_enabled and sm.logMonoTime.get('slcVisionObservation', 0):
      self.vision_diagnostic = acc.Observation(acc.ObservationKind.STALE)
    else:
      self.vision_diagnostic = acc.Observation(acc.ObservationKind.UNKNOWN)
    if self._maps_selected:
      pair = clock_pair_ns() if now_boot_ns is None else (now_ns, now_boot_ns)
      if pair is not None:
        received = bool(sm.updated.get('mapdOut', False))
        try:
          frame = (copy_frame(sm['mapdOut'], event_valid=bool(sm.valid.get('mapdOut', False)),
                              event_boot_ns=int(sm.logMonoTime.get('mapdOut', 0))) if received else None)
        except (AttributeError, ValueError, TypeError, OverflowError):
          frame = None  # malformed current message revokes held map evidence
        values[sel.Source.MAP] = self.map_source.step(frame, received=received,
          now_boot_ns=pair[1], transport_alive=bool(sm.alive.get('mapdOut', False)),
          drive_session=self.session_id, car_fingerprint=str(CP.carFingerprint))
      else:
        self.map_source.reset()
        values[sel.Source.MAP] = acc.Observation(acc.ObservationKind.STALE)
    # Vision still requires its independent source-specific qualification.
    return values

  def _offer_policy(self, observations: dict[sel.Source, acc.Observation]) -> sel.SelectionPolicy:
    """The source with the newest number holds the offer; a source going quiet hands nothing over."""
    policy = self.settings.selection
    considered = sel.select_limit(observations, policy).considered
    if self._offered not in considered:
      self._seen.clear()  # nothing offered yet, or its source was switched off: every current number is new
    fresh = dict.fromkeys(sel.Source, acc.Observation(acc.ObservationKind.ABSENT))
    for source in considered:
      observation = observations[source]
      candidate = observation.candidate
      if observation.kind is acc.ObservationKind.ABSENT:
        self._seen.pop(source, None)  # only the dashboard reports "no sign"; its next number is new
      elif observation.kind is acc.ObservationKind.VALID and candidate is not None and candidate.speed_mps != self._seen.get(source):
        self._seen[source] = candidate.speed_mps
        fresh[source] = observation
    # Saved source order only breaks ties between numbers that arrive together.
    newest = sel.select_limit(fresh, policy).selected_source
    if newest is not None:
      self._offered = newest
    if self._offered in considered:
      return replace(policy, mode=sel.SelectionMode.ORDERED, slots=(self._offered, None))
    return policy

  def _smoothed_ego_delta(self, ego, CP, sample_ns: int, *, standstill: bool) -> float | None:
    """Estimate dashboard calibration without feeding its display steps into cruise."""
    if (ego.status is not sd.DomainStatus.VALID or ego.raw_mps is None or ego.cluster_mps is None or
        standstill or ego.raw_mps <= 0. or ego.cluster_mps <= 0.):
      self._ego_delta_key = None
      return None
    key = (str(CP.brand), str(CP.carFingerprint))
    delta = ego.cluster_mps - ego.raw_mps
    if key != self._ego_delta_key or sample_ns < self._ego_sample_ns:
      self._ego_delta_mps = delta
    elif sample_ns > self._ego_sample_ns:
      dt = (sample_ns - self._ego_sample_ns) / 1e9
      self._ego_delta_mps += dt / (2.0 + dt) * (delta - self._ego_delta_mps)
    self._ego_delta_key, self._ego_sample_ns = key, sample_ns
    return max(0., self._ego_delta_mps)

  def _frame(self, sm, CP, now_ns: int, now_boot_ns: int | None, action: acc.DriverAction | None, adopt: acc.AdoptRequest | None,
             classified: arb.Result | None, *, wheel_override_blocked: bool) -> comp.Frame:
    car_fresh = _fresh(sm, "carState", now_ns) and not sm["carState"].canTimeout
    controls_fresh = _fresh(sm, "controlsState", now_ns)
    selfdrive_fresh = _fresh(sm, "selfdriveState", now_ns)
    car_control_fresh = _fresh(sm, 'carControl', now_ns)
    car_state, controls, selfdrive = sm["carState"], sm["controlsState"], sm["selfdriveState"]
    long_active = str(controls.longControlState) != "off" if controls_fresh else False
    host_long = bool(CP.openpilotLongitudinalControl and long_active and car_control_fresh and sm['carControl'].longActive and
                     selfdrive.enabled and car_fresh and selfdrive_fresh)
    long_enabled = bool(car_fresh and controls_fresh and selfdrive_fresh and car_control_fresh and
                        selfdrive.enabled and sm['carControl'].enabled)
    if 'aolAxisState' in sm.logMonoTime:
      axis = current_axis(sm, now_ns=now_ns)
      long_enabled = long_enabled and bool(axis is not None and axis.nativeAcknowledged and axis.desiredLongitudinal)
    lateral = bool(car_control_fresh and sm['carControl'].latActive and selfdrive_fresh)
    authority = _authority(CP, sm, host_long, lateral, long_enabled=long_enabled)
    if authority.owner is acc.LongitudinalOwner.STOCK and CP.brand == 'hyundai':
      from opendbc.car.hyundai.software_cruise import selected as button_cruise_selected
      if (button_cruise_selected(CP) and car_fresh and controls_fresh and selfdrive_fresh and
          car_control_fresh and selfdrive.active and sm['carControl'].enabled and car_state.canValid and
          car_state.cruiseState.available and str(car_state.gearShifter) == 'drive' and
          not (car_state.standstill or car_state.brakePressed or car_state.gasPressed or car_state.accFaulted)):
        authority = replace(authority, owner=acc.LongitudinalOwner.CRUISE_BUTTONS)
    # Native pedal handoff keeps the engagement while the driver controls acceleration.
    authority = replace(authority, accelerator_override=bool(CP.openpilotLongitudinalControl and long_enabled and car_state.gasPressed))
    selected = float(car_state.vCruise) if car_fresh and acc.number(car_state.vCruise) else 0.0
    selected_cluster = float(car_state.vCruiseCluster) if car_fresh and acc.number(car_state.vCruiseCluster) else None
    # Filtered ego speed can undershoot zero after the wheels stop.
    ego_speeds = (car_state.vEgo, car_state.vEgoCluster)
    ego_valid = car_fresh and all(type(speed) in (int, float) and math.isfinite(speed) and
                                  (car_state.standstill or speed >= 0.) for speed in ego_speeds)
    ego = (sd.SpeedPair(sd.DomainStatus.VALID, max(0., ego_speeds[0]), max(0., ego_speeds[1]), self.session_id, now_ns)
           if ego_valid else sd.SpeedPair(sd.DomainStatus.STALE if sm.logMonoTime.get("carState", 0) else sd.DomainStatus.UNKNOWN))
    host = comp.HostState(bool(CP.openpilotLongitudinalControl), host_long, bool(selfdrive.enabled and selfdrive_fresh),
                          bool(controls.forceDecel) if controls_fresh else True, selected, selected_cluster)
    observations = self._observations(sm, CP, now_ns, now_boot_ns)
    policy = self._offer_policy(observations)
    wheel_enabled = (self.settings.wheel_override and not CP.pcmCruise and car_fresh and car_state.canValid and
                     V_CRUISE_MIN <= selected <= V_CRUISE_MAX and selected_cluster == selected and
                     not car_state.brakePressed)
    wheel_blocked = wheel_override_blocked or car_state.standstill or car_state.cruiseState.standstill
    frame = comp.Frame(now_ns, observations, policy, authority,
                      self.settings.acceptance, self.settings.offsets,
                      sd.DomainStatus.VALID if car_fresh and selected_cluster is not None else sd.DomainStatus.STALE,
                      ego, bool(car_state.gasPressed) if car_fresh else False, host, action=action, adopt=adopt,
                      classified_cruise=classified, is_metric=self.is_metric, pedal_override=self.settings.pedal_override,
                      wheel_override_enabled=wheel_enabled, wheel_override_blocked=wheel_blocked,
                      filtered_ego_delta_mps=self._smoothed_ego_delta(
                        ego, CP, int(sm.logMonoTime.get('carState', 0)), standstill=bool(car_state.standstill)))
    maps_selected = self._maps_selected
    encounter = self.advance.encounter
    if not maps_selected and encounter is None:
      return frame
    current = sel.select_limit(observations, policy).observation.candidate
    accepted = self.state.acceptance.accepted
    # Confirm the old cap before a short zone can offer its exit preview.
    if (encounter is not None and accepted is not None and accepted == encounter.applied_preview and
        current is not None and current.speed_mps == accepted.candidate.speed_mps):
      self.history_limit = accepted
    shown = self.state.acceptance.presentation
    if encounter is not None and shown is not None and current is not None and current != self.last_received:
      identity = self.state.acceptance.next_presentation_id
      self.state = replace(self.state, acceptance=replace(self.state.acceptance,
        presentation=acc.Presentation(identity, shown.candidate), next_presentation_id=identity+1))
    if not maps_selected and encounter is not None:
      self.advance = Advance()
      self.map_source.reset()
      self.current_presentation = None
      self.advance.retired_cap = encounter.applied_preview
      self.advance.retired_pending_speed_mps = encounter.speed_mps
      proposals = None
    elif (adopt is not None and encounter is not None and
        adopt.candidate == self.last_received == current):
      self.advance.use_current(adopt.candidate)
      proposals = None
    else:
      rejected = self.state.acceptance.rejected
      # Give the current Maps limit its own decision before previewing the exit.
      current_unresolved = (current is not None and current.source == 'map' and current.speed_mps not in (
                              accepted.candidate.speed_mps if accepted is not None else None,
                              rejected.speed_mps if rejected is not None else None))
      proposals = self.advance.propose(observations, policy, self.map_source.upcoming,
        current_way_id=self.map_source.way_id, higher_seconds=self.settings.advance_higher_seconds,
        lower_seconds=self.settings.advance_lower_seconds,
        speed_mps=float(car_state.vEgo) if ego_valid else None,
        standstill=bool(car_state.standstill) or str(car_state.gearShifter) == 'reverse',
        can_offer=self.settings.enabled and authority.can_control and not host.force_decel,
        confirmation_active=authority.can_control, now_ns=now_ns, pending=self.state.acceptance.pending, live=current,
        current_unresolved=current_unresolved)
    pending = self.state.acceptance.pending
    if pending is not None and pending.candidate.source == 'map' and pending.candidate.speed_mps == self.advance.retired_pending_speed_mps:
      self.state = replace(self.state, acceptance=replace(self.state.acceptance,
        observation=acc.Observation(acc.ObservationKind.UNKNOWN), pending=None, presentation=None, timer_running=False))
    preview_reverted = accepted is not None and accepted == self.advance.retired_cap and accepted != self.history_limit
    if preview_reverted:
      self.state = replace(self.state, acceptance=replace(self.state.acceptance, accepted=self.history_limit))
    return replace(frame, adoption_observations=proposals, confirmation_started_ns=self.advance.started_ns,
                   preview_reverted=preview_reverted)

  def _action(self, request: Action | None, now_ns: int) -> tuple[acc.DriverAction | None, acc.AdoptRequest | None, int | None]:
    if request is None or request.session_id != self.session_id or request.kind not in ("accept", "reject", "adopt"):
      return None, None, None
    if request.sequence_id <= self.last_ui_sequence:
      return None, None, None
    self.last_ui_sequence = request.sequence_id
    shown = self.state.acceptance.presentation
    if shown is None and request.kind == 'adopt':
      shown = self.current_presentation
    if shown is None or shown.presentation_id != request.presentation_id:
      return None, None, None
    action_id = self.ledger.last_action_id + 1
    context = self.state.override.context if self.set_speed_rule and self.state.override is not None else None
    context_id = context.context_id if context is not None else 'slc-presentation'
    begun = arb.step(self.ledger, arb.BeginAction(self.session_id, action_id, arb.Origin.DRIVER_OTHER, context_id),
                     now_ns=now_ns)
    self.ledger = begun.state
    if begun.errors:
      return None, None, None
    if request.kind == "adopt":
      assert shown is not None
      return None, acc.AdoptRequest(self.session_id, action_id, request.presentation_id, shown.candidate), action_id
    kind = acc.ActionKind.ACCEPT if request.kind == "accept" else acc.ActionKind.REJECT
    return acc.DriverAction(self.session_id, action_id, request.decision_id, kind, request.observed_ns), None, action_id

  def step(self, sm, CP, *, now_ns: int, now_boot_ns: int | None = None, request: Action | None = None,
           cruise_event: CruiseEvent | None = None, confirmation_grace_ns: int = 0, wheel_override_blocked: bool = False) -> Output:
    # Tesla set-speed rule: on a Model 3/Y whose software SET is mirrored to the car, SLC writes SET (limit plus
    # offset) through card instead of capping beneath it. The planner host follows the saved switch.
    self.set_speed_rule = bool(self.settings.set_speed_rule and tesla_set_speed_selected(CP))
    # A current selfdriveState saying openpilot is disengaged (not a stale or missing one) ends the engagement.
    disengaged = self.set_speed_rule and _fresh(sm, 'selfdriveState', now_ns) and not sm['selfdriveState'].enabled
    if disengaged:
      self._end_engagement()
    old_pending = self.state.acceptance.pending
    if self.command_status == 'issued' and now_ns > self.command_expiry_ns:
      self.command_status = 'expired'
    classified = self._cruise(cruise_event, sm, now_ns) if request is None else None
    if self.set_speed_rule and cruise_event is not None and request is None:
      self._command_receipt(cruise_event, sm, now_ns)
    action, adopt, action_id = self._action(request, now_ns)
    if cruise_event is not None and request is None:
      action, adopt, action_id = self._physical_action(cruise_event, sm, now_ns)
    if (adopt is not None and self._maps_selected and self.advance.encounter is not None and self.last_received is not None and
        (request is None or self.state.acceptance.pending is None)):
      # Explicit adoption uses the current road, including SET over an old early prompt.
      shown = acc.Presentation(adopt.presentation_id, self.last_received)
      adopt = replace(adopt, candidate=shown.candidate)
      self.state = replace(self.state, acceptance=replace(self.state.acceptance, presentation=shown, pending=None, timer_running=False,
        observation=acc.Observation(acc.ObservationKind.VALID, shown.candidate)))
    wheel_since = 0
    if (classified is not None and cruise_event is not None and cruise_event.button == 'accel' and
        not cruise_event.long_press and cruise_event.selected_mps > cruise_event.previous_mps and
        abs(float(sm['carState'].vCruise) / 3.6 - cruise_event.selected_mps) <= 0.0001 and
        0 < cruise_event.wheel_override_since_ns <= cruise_event.observed_ns and cruise_event.session_id == self.session_id and
        _fresh(sm, 'slcDashboardObservation', now_ns) and
        cruise_event.producer_session == str(sm['slcDashboardObservation'].producerSessionId)):
      wheel_since = cruise_event.wheel_override_since_ns
    frame = self._frame(sm, CP, now_ns, now_boot_ns, action, adopt, classified, wheel_override_blocked=wheel_override_blocked)
    frame = replace(frame, confirmation_grace_ns=confirmation_grace_ns, wheel_override_since_ns=wheel_since)
    if self.set_speed_rule:
      # A written SET is felt at once, so automatic adoption waits and a new source must hold before it counts. An early
      # Maps preview is offered the chosen number of seconds ahead, so it is adopted when offered, without the wait.
      wait = 0 if frame.confirmation_started_ns is not None else acc.AUTOMATIC_ADOPTION_NS
      frame = replace(frame, set_speed_rule=True, set_speed_ready=self._set_speed_ready(sm),
                      acceptance_policy=replace(frame.acceptance_policy, automatic_adoption_ns=wait,
                                                source_switch_ns=acc.SOURCE_SWITCH_NS))
      if frame.preview_reverted and self.state.override is not None:
        # The withdrawn preview's SET is no longer the accepted limit's own value.
        self.state = replace(self.state, override=replace(self.state.override, applied_selected_mps=None))
    result = comp.step(self.state, frame)
    self.state = result.state
    self.advance.observe(result)
    if not result.errors and result.acceptance is not None:
      accepted = self.state.acceptance.accepted
      encounter = self.advance.encounter
      provisional = encounter is not None and not encounter.crossed and accepted == encounter.applied_preview
      if result.acceptance.history_write is not None and not provisional:
        self.history_limit = accepted
      elif accepted is not None and accepted != self.history_limit and result.selection is not None:
        current = sel.select_limit(frame.observations, frame.selection_policy).observation.candidate
        if current is not None and current == result.selection.observation.candidate and current.speed_mps == accepted.candidate.speed_mps:
          self.history_limit = accepted
    if self.state.acceptance.presentation is None and self.advance.encounter is not None:
      current = sel.select_limit(frame.observations, frame.selection_policy).observation.candidate
      if current is not None and (self.current_presentation is None or self.current_presentation.candidate != current):
        identity = self.state.acceptance.next_presentation_id
        self.current_presentation = acc.Presentation(identity, current)
        self.state = replace(self.state, acceptance=replace(self.state.acceptance, next_presentation_id=identity+1))
    action_result = None
    if action_id is not None:
      if result.acceptance is not None:
        action_result = arb.resolve_acceptance(self.ledger, action_id, result.acceptance, now_ns=now_ns)
        self.ledger = action_result.state
      completed = arb.step(self.ledger, arb.CompleteAction(self.session_id, action_id), now_ns=now_ns)
      self.ledger = completed.state
    # No SET write while disengaged: card could not apply it, and the next engagement starts afresh (_end_engagement).
    command = self._command(result, frame, sm, now_ns, old_pending, action, adopt) if self.set_speed_rule and not disengaged else None
    result = replace(result, state=self.state)
    message = self._message(now_ns, result, sm, frame)
    if action_result is not None and action_result.status == 'resolved':
      self._ui_receipt = (request.sequence_id, str(message.slcState.actionStatus)) if request is not None else None
      state = message.slcState
      if (request is not None and request.kind == 'adopt' and state.actionStatus == 'adopt' and
          0 < request.wheel_observed_ns <= (request.observed_ns or 0) <= now_ns <= request.wheel_observed_ns + WHEEL_ACTION_MAX_AGE_NS and
          frame.authority.can_control and not frame.host.force_decel and state.hasAcceptedAdjustedLimit and not state.acceptedIsPreview):
        state.wheelAdoptMonoTime = request.wheel_observed_ns
        state.wheelAdoptTargetMps = state.acceptedAdjustedLimit
    receipt = self._ui_receipt
    if receipt is not None:
      message.slcState.actionSequenceId, message.slcState.actionStatus = receipt
    return Output(result, message, action_result, command)

  def _command(self, result: comp.Result, frame: comp.Frame, sm, now_ns: int, old_pending: acc.PendingDecision | None,
               action: acc.DriverAction | None, adopt: acc.AdoptRequest | None):
    """Ask card to write the accepted limit plus offset into SET: once per accepted limit, again after an explicit
    adopt, and again while an unanswered or refused command still finds SET where it was."""
    decision = result.acceptance
    override = result.state.override
    if result.errors or decision is None or override is None:
      return None
    accepted = decision.state.accepted
    if (decision.state.pending is not None and self.commanded_acceptance == accepted and
        self.command_status in ('issued', 'expired', 'rejected')):
      # Another candidate interrupted this command; only a new acceptance or an explicit adopt may issue again.
      self.command_interrupted = True
    current = result.selection.observation.candidate if result.selection is not None else None
    if (decision.basis not in ('accepted', 'driver_accept', 'driver_adopt') or accepted is None or
        decision.state.pending is not None or decision.authority is None or not decision.authority.can_control or
        result.coordinate is None or result.domain is None or result.domain.context is None or current is None or
        current.speed_mps != accepted.candidate.speed_mps or override.persistent_selected_mps is not None):
      return None
    # An accepted early Maps preview (Adopt limits early) is written like any accepted limit. If it is withdrawn before
    # the car reaches it, acceptance returns to the road's limit, which is then a different acceptance and is written back.
    target = result.domain.context.effective_cluster_mps
    selected_kph = float(sm['carState'].vCruise)
    if (not acc.number(selected_kph, positive=True) or selected_kph >= 255 or
        not V_CRUISE_MIN / 3.6 <= target <= V_CRUISE_MAX / 3.6):
      return None
    if sd.set_speed_matches(target, selected_kph, float(sm['carState'].vCruiseCluster), self.is_metric):
      if not self._set_speed_ready(sm):
        return None
      self.commanded_acceptance = accepted
      self.command_status = 'applied'
      self.state = replace(self.state, override=replace(override, applied_selected_mps=selected_kph / 3.6))
      return None
    if (self.commanded_acceptance == accepted and ov.explicit_adoption(decision) is None and
        (self.command_interrupted or self.command_status in ('issued', 'applied') or
         abs(selected_kph / 3.6 - self.command_expected_mps) > 0.1)):
      return None
    source = result.selection.selected_source if result.selection is not None else None
    if source is None:
      return None
    evidence = sm['slcDashboardObservation']
    expiry = now_ns + int(2e9 / SERVICE_LIST['slcState'].frequency)
    if source is sel.Source.VISION:
      evidence = sm['slcVisionObservation'].vision
    if source in (sel.Source.DASHBOARD, sel.Source.VISION):
      expiry = min(expiry, int(evidence.validUntilMonoTime))
    if expiry <= now_ns:
      return None
    self.commanded_acceptance = accepted
    self.last_command_id += 1
    self.command_status = 'issued'
    self.command_interrupted = False
    self.command_issued_ns = now_ns
    self.command_expiry_ns = expiry
    self.set_speed_after_ns = max(self.set_speed_after_ns, expiry)
    self.command_expected_mps = selected_kph / 3.6
    self.command_target_mps = target
    self.command_card_producer = str(sm['slcDashboardObservation'].producerSessionId)
    command = messaging.new_message('slcCruiseCommand')
    command.valid = True
    command.logMonoTime = now_ns
    record = command.slcCruiseCommand
    record.kind = 'adoptAcceptedLimit'
    record.source = source.value
    record.sessionId = self.session_id
    record.commandId = self.last_command_id
    record.actionId = action.sequence_id if action is not None else adopt.sequence_id if adopt is not None else 0
    record.decisionId = old_pending.decision_id if old_pending is not None else 0
    shown = self.state.acceptance.presentation
    record.presentationId = shown.presentation_id if shown is not None else 0
    if source in (sel.Source.DASHBOARD, sel.Source.VISION):
      record.sourceProducerSessionId = str(evidence.producerSessionId)
      record.sourceEpisode = int(evidence.episode)
      record.sourceObservedMonoTime = int(evidence.observedMonoTime)
      record.sourceValidUntilMonoTime = int(evidence.validUntilMonoTime)
    record.issuedMonoTime = now_ns
    record.expiresMonoTime = expiry
    record.expectedSelectedMps = selected_kph / 3.6
    record.targetMps = target
    return command

  def _message(self, now_ns: int, result: comp.Result, sm, frame: comp.Frame):
    message = messaging.new_message("slcState")
    message.logMonoTime = now_ns
    message.valid = not result.errors
    state = message.slcState
    current_selection = sel.select_limit(frame.observations, frame.selection_policy)
    state.sessionId = self.session_id
    # Display metadata is copied from the same qualified inputs used by selection.
    enabled_sources = (set(self.settings.selection.slots) if self.settings.selection.mode == sel.SelectionMode.ORDERED
                       else set(sel.PRIMARY_ORDER if sel.Source.VISION in self.settings.selection.slots else sel.PRIMARY_ORDER[:2]))
    if self.settings.selection.online_fallback:
      enabled_sources.add(sel.Source.ONLINE)
    rows = state.init('sourceReadings', len(sel.Source))
    for row, source in zip(rows, sel.Source, strict=True):
      observation = frame.observations.get(source)
      row.source = source.value
      row.enabled = bool(self.settings.display and source in enabled_sources)
      row.observationKind = observation.kind.value if observation is not None else 'unknown'
      if observation is not None and observation.kind == acc.ObservationKind.VALID and observation.candidate is not None:
        row.speedLimit = observation.candidate.speed_mps
    state.frameMonoTime = now_ns
    state.enabled = self.settings.enabled
    state.displayOnly = self.settings.display and not self.settings.enabled
    state.observationKind = current_selection.observation.kind.value
    state.source = current_selection.selected_source.value if current_selection.selected_source is not None else 'none'
    if current_selection.observation.candidate is not None:
      state.speedLimit = current_selection.observation.candidate.speed_mps
      self.last_received = current_selection.observation.candidate
    if self.advance.boundary_id and result.selection is not None and result.selection.observation.candidate is not None:
      state.upcomingBoundaryId = self.advance.boundary_id
      state.upcomingSpeedLimit = result.selection.observation.candidate.speed_mps
    accepted = result.state.acceptance.accepted
    if accepted is not None:
      state.hasAccepted = True
      state.acceptedMonoTime = accepted.accepted_at_ns
      state.acceptedSpeedLimit = accepted.candidate.speed_mps
      state.acceptedSource = accepted.candidate.source
      state.acceptedIsPreview = accepted != self.history_limit and self.advance.encounter is not None and accepted == self.advance.encounter.applied_preview
    if result.domain is not None and result.domain.context is not None:
      state.offset = result.domain.context.offset_mps
    # Publish the qualified domain coordinate; a raw cap is not a cluster value.
    context = result.domain.context if result.domain is not None else None
    if context is not None:
      state.hasEffectiveClusterTarget = True
      state.effectiveClusterTarget = result.coordinate.cluster_target_mps if result.coordinate is not None else context.effective_cluster_mps
    if result.ceiling is not None:
      state.hasCeiling = True
      state.effectiveCap = result.ceiling.speed_mps
      state.isLimitingMaxSet = context is not None and sd.limit_caps_set(context, self.is_metric)
    elif self.set_speed_rule and context is not None and accepted is not None:
      # No cap is published; the limit is in use while SET is the value card writes for it.
      state.isLimitingMaxSet = sd.set_speed_matches(context.effective_cluster_mps, frame.host.driver_v_cruise_kph,
                                                    frame.host.selected_cluster_kph, self.is_metric)
    pending = result.state.acceptance.pending
    # Only an already-captured response can finish an expired presentation.
    if pending is not None and not pending.automatic and pending.active_elapsed_ns >= acc.CONFIRMATION_NS:
      pending = None
    if pending is not None:
      state.hasPending = True
      state.pendingSpeedLimit = pending.candidate.speed_mps
      state.pendingSource = pending.candidate.source
      state.decisionId = pending.decision_id
      state.automaticAdoptionPending = pending.automatic
      state.pendingSinceMonoTime = now_ns - pending.active_elapsed_ns
    wheel_active = result.coordinate is not None and result.coordinate.basis == 'wheel'
    state.wheelOverrideSince = result.state.wheel_override_since_ns if not result.errors else 0
    if self.set_speed_rule and result.state.override is not None:
      # An override here is the driver's own held SET; the accelerator never makes one.
      state.driverOverrideActive = result.state.override.persistent_selected_mps is not None
      state.overrideBasis = 'persistent' if state.driverOverrideActive else 'none'
      state.retainedOverride = state.driverOverrideActive
      state.commandId = self.last_command_id
      state.commandStatus = self.command_status
    else:
      state.driverOverrideActive = wheel_active or result.ceiling is not None and result.state.pedal_target_mps > 0.
      state.overrideBasis = 'wheel' if wheel_active else (
        ('pedal' if frame.pedal_pressed else 'persistent') if state.driverOverrideActive else 'none')
    shown = result.state.acceptance.presentation
    ego = frame.ego_pair
    ego_delta = ego.delta_mps if ego.status is sd.DomainStatus.VALID else 0.0
    if self.last_received is not None:
      state.lastReceivedSpeedLimit = self.last_received.speed_mps
      state.lastReceivedSource = self.last_received.source
      state.lastReceivedAdjustedLimit = sd.adjusted_limit(self.last_received.speed_mps, self.settings.offsets, minimum_target_mps=ego_delta) or 0.0
    for candidate, value_field, flag_field in (
      (accepted.candidate if accepted is not None else None, 'acceptedAdjustedLimit', 'hasAcceptedAdjustedLimit'),
      (pending.candidate if pending is not None else None, 'pendingAdjustedLimit', 'hasPendingAdjustedLimit'),
      (current_selection.observation.candidate, 'presentationAdjustedLimit', 'hasPresentationAdjustedLimit'),
    ):
      value = (sd.adjusted_limit(candidate.speed_mps, self.settings.offsets, minimum_target_mps=ego_delta)
               if candidate is not None else None)
      if value is not None:
        setattr(state, value_field, value)
        setattr(state, flag_field, True)
    if state.hasPresentationAdjustedLimit and not self.advance.boundary_id:
      state.offset = float(state.presentationAdjustedLimit) - float(state.speedLimit)
    # A manual choice keeps its presentation through source gaps.
    if shown is not None and (pending is None or pending.candidate == shown.candidate):
      state.presentationId = shown.presentation_id
    elif pending is None and self.current_presentation is not None and self.current_presentation.candidate == current_selection.observation.candidate:
      state.presentationId = self.current_presentation.presentation_id
    state.status = result.status
    if state.source == 'dashboard' and state.observationKind == 'valid':
      evidence = sm['slcDashboardObservation']
      state.sourceProducerSessionId = str(evidence.producerSessionId)
      state.sourceEpisode = int(evidence.episode)
      state.sourceObservedMonoTime = int(evidence.observedMonoTime)
      state.sourceValidUntilMonoTime = int(evidence.validUntilMonoTime)
    elif state.source == 'vision' and state.observationKind == 'valid' and (self.vision_control_qualified or self.vision_display_qualified):
      evidence = sm['slcVisionObservation'].vision
      state.sourceProducerSessionId = str(evidence.producerSessionId)
      state.sourceEpisode = int(evidence.episode)
      state.sourceObservedMonoTime = int(evidence.observedMonoTime)
      state.sourceValidUntilMonoTime = int(evidence.validUntilMonoTime)
    receipt = result.acceptance.action_receipt or result.acceptance.adoption_receipt if result.acceptance else None
    if receipt is not None:
      state.actionSequenceId = receipt.sequence_id
      state.actionStatus = receipt.status
    return message
