"""Generic lifetime holder for a car-owned prepublication startup transaction."""
import threading
import time

from opendbc.car.gm.lateral import lane_centering_supported as gm_lane_centering_supported
from opendbc.car.gm.values import CAR as GM_CAR, GMFlags, is_volt_ascm_longitudinal, is_volt_sdgm_profile


class VehicleStartupOwner:
  def __init__(self, owner=None):
    # Explicit-CI callers may supply an already prepared car-owned decision.
    self.owner = owner
    self.send_lock = threading.Lock()

  def prepare(self, cp, interface, callbacks, *, requested, admission, defer_until_controls=False, ready_reset=False):
    factory = getattr(interface, 'startup_owner', None)
    if factory is None:
      return cp
    recv, send = callbacks
    def locked_send(frames):
      with self.send_lock:
        send(frames)
    owner = factory(cp, (recv, locked_send), requested=requested)
    if owner is None:
      return cp
    # Register before any ECU request so a partially constructed Card can close.
    self.owner = owner
    if ready_reset:
      owner.ready_reset = True
    prepare = getattr(owner, 'prepare_when_controls_ready', owner.prepare) if defer_until_controls else owner.prepare
    return prepare(admission=admission)

  def configure(self, ci):
    required = getattr(type(ci), 'startup_required', None)
    if required is not None and required(ci.CP):
      matches = getattr(self.owner, 'prepared_for', None)
      if matches is None or not matches(ci.CP):
        raise RuntimeError('Car interface requires a matching prepared startup owner')
    if self.owner is not None:
      self.owner.configure(ci)

  def finalize_aol_configuration(self, ci):
    finalize = getattr(self.owner, 'finalize_aol_configuration', None)
    if finalize is not None:
      finalize(ci)
    finalize_interface = getattr(ci, 'finalize_aol_configuration', None)
    if finalize_interface is not None:
      finalize_interface()

  def seal_publication(self):
    if self.owner is not None:
      self.owner.seal_publication()

  def check(self):
    if self.owner is not None:
      self.owner.check()

  def after_state(self, **context):
    if self.owner is not None:
      self.owner.after_state(**context)

  def consume_cruise_resume(self):
    return self.owner.consume_cruise_resume() if self.owner is not None else None

  def before_control(self, *, configured, ci, now_ns, control_current):
    return self.owner is None or self.owner.before_control(
      configured=configured, sources_current=self.owner.sources_current(ci, now_ns), control_current=control_current)

  def maintain(self, *, configured):
    if self.owner is not None:
      self.owner.maintain(configured=configured)

  def sent(self, frames, *, valid):
    if self.owner is not None:
      self.owner.sent(frames, valid=valid)

  def close(self):
    if self.owner is not None:
      self.owner.close()


class VehicleKeepalive:
  """Card startup keepalives and post-handoff checks."""

  def ioniq6_post_handoff_sources_current(self):
    """A parser's invalid grace is not proof of post-transaction warmup."""
    from opendbc.can.parser import MAX_BAD_COUNTER
    floor = getattr(self, 'ioniq6_handoff_source_floor_ns', 0)
    if floor <= 0:
      return False
    now = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    sources = [source for parser in self.CI.can_parsers.values()
               for source in parser.message_states.values() if not source.ignore_alive]
    return bool(sources) and all(
      source.timestamps and floor < source.timestamps[-1] <= now and
      now - source.timestamps[-1] <= source.timeout_threshold and source.counter_fail < MAX_BAD_COUNTER
      for source in sources)

  def observe_ioniq6_long_authority(self, can_list, CS):
    if getattr(self, 'ioniq6_long_selected', False) and self.ioniq6_long_lost:
      CS.canValid = False
      return
    if not self.ioniq6_long_prearmed:
      return
    CAN = self.CI.CC.CAN
    if any((src == CAN.ECAN and address in (0x1A0, 0x1BA, 0x1E5)) or (src == CAN.ACAN and address == 0x100)
           for _, packet in can_list for address, _, src in packet):
      self.ioniq6_long_lost = True
    if self.ioniq6_host_warmed:
      if not CS.canValid:
        self.ioniq6_long_lost = True
    elif CS.canValid and self.ioniq6_post_handoff_sources_current():
      self.ioniq6_host_warmed = True
    if self.ioniq6_long_lost:
      CS.canValid = False
      if self.ioniq6_keepalive is not None:
        self.ioniq6_keepalive.stop()

  def ioniq6_startup_keepalive(self):
    return bool(getattr(self, 'ioniq6_long_prearmed', False) and not self.ioniq6_long_lost)

  def ioniq6_panda_matches(self):
    panda_states = self.sm['pandaStates']
    return bool(
      self.sm.valid['pandaStates'] and self.sm.alive['pandaStates'] and
      len(panda_states) == len(self.CP.safetyConfigs) and
      all(ps.safetyModel == config.safetyModel and ps.safetyParam == config.safetyParam and
          ps.alternativeExperience == self.CP.alternativeExperience and not ps.safetyRxChecksInvalid
          for ps, config in zip(panda_states, self.CP.safetyConfigs, strict=False))
    )

  def gm_startup_keepalive(self):
    # Every GM EPS needs a continuous neutral stream after the camera relay opens,
    # including while the host is still initializing and the vehicle is in reverse.
    return (getattr(getattr(self, 'CP', None), 'brand', None) == 'gm' and not self.CP.passive)

  def volt_sdgm_startup_keepalive(self):
    if getattr(getattr(self, 'CP', None), 'brand', None) != 'gm':
      return False
    return (is_volt_sdgm_profile(self.CP, longitudinal=True) and self.CP.safetyConfigs[0].safetyParam == 0x5007)

  def volt_startup_keepalive(self):
    if getattr(getattr(self, 'CP', None), 'brand', None) != 'gm':
      return False
    return (self.volt_sdgm_startup_keepalive() or
            self.CP.alternativeExperience == 32 and not self.CP.flags & GMFlags.PEDAL_LONG and
            (is_volt_ascm_longitudinal(self.CP) or
             self.CP.carFingerprint == GM_CAR.CHEVROLET_VOLT_ASCM and self.CP.pcmCruise and
             not self.CP.openpilotLongitudinalControl and gm_lane_centering_supported(self.CP)))

  def ev6_startup_keepalive(self):
    from opendbc.car.hyundai.ev6_startup import EV6Startup, required
    from opendbc.car.hyundai.ecu_startup import Outcome
    owner = getattr(getattr(self, 'vehicle_startup', None), 'owner', None)
    return (isinstance(owner, EV6Startup) and owner.outcome in (Outcome.PENDING, Outcome.SENT_UNCONFIRMED) and
            owner.ready and owner.published and owner.ci is self.CI and not owner.closed and
            required(self.CP))

  def classic_startup_keepalive(self):
    from opendbc.car.hyundai.g90_startup import G90Startup
    from opendbc.car.hyundai.classic_long_aol import qualified
    from opendbc.car.hyundai.legacy_long_aol import qualified as legacy_qualified
    from opendbc.car.hyundai.ecu_startup import Outcome
    owner = getattr(getattr(self, 'vehicle_startup', None), 'owner', None)
    return (isinstance(owner, G90Startup) and owner.outcome in (Outcome.PENDING, Outcome.SENT_UNCONFIRMED) and
            owner.ready and owner.published and owner.ci is self.CI and not owner.closed and
            (qualified(self.CP) or legacy_qualified(self.CP)))

  def torque_ev_startup_keepalive(self):
    from opendbc.car.hyundai.torque_ev_startup import TorqueEVStartup, required
    from opendbc.car.hyundai.ecu_startup import Outcome
    owner = getattr(getattr(self, 'vehicle_startup', None), 'owner', None)
    from opendbc.car.hyundai.generic_hda2_startup import GenericHDA2Startup, deferred_long
    return (isinstance(owner, (TorqueEVStartup, GenericHDA2Startup)) and owner.outcome in (Outcome.PENDING, Outcome.SENT_UNCONFIRMED) and
            owner.ready and owner.published and owner.ci is self.CI and not owner.closed and
            (required(self.CP) or (isinstance(owner, GenericHDA2Startup) and deferred_long(self.CP))))

  def mixed_startup_keepalive(self):
    from opendbc.car.hyundai.blended_longitudinal import BlendedStartup
    owner = getattr(getattr(self, 'vehicle_startup', None), 'owner', None)
    from opendbc.car.hyundai.ioniq5pe_startup import PEPendingStartup
    return (isinstance(owner, (BlendedStartup, PEPendingStartup)) and owner.owner.published and not owner.closed and
            (owner.pending_target or owner.owner.active()))

  def prepare_pe_restoration(self):
    from opendbc.car.hyundai.ioniq5pe_startup import PEPendingStartup
    owner = getattr(getattr(self, 'vehicle_startup', None), 'owner', None)
    if not isinstance(owner, PEPendingStartup) or not (owner.session_attempted or owner.takeover_attempted) or owner.restored:
      return True
    owner.quiesce()


    self.params.put_bool('ControlsReady', False)
    deadline = time.monotonic() + 1.
    while time.monotonic() < deadline:
      if self.startup_diagnostic_admission():
        return True
      time.sleep(.01)
    return False
