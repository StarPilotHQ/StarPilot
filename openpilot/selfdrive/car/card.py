from openpilot.starpilot.gps.publisher import CarGpsPublisher
#!/usr/bin/env python3
import json
import os
import time
import threading
import uuid
from importlib import import_module
from typing import cast

import openpilot.cereal.messaging as messaging

from openpilot.cereal import log
from opendbc.car.structs import car

from openpilot.common.params import Params, UnknownKeyName
from openpilot.starpilot.car import brake_lights as lamp_detection
from openpilot.common.realtime import config_realtime_process, Priority, Ratekeeper
from openpilot.common.swaglog import cloudlog, ForwardingHandler
from openpilot.starpilot.conditional_mode.ui_action import fresh_service

from opendbc.car import DT_CTRL, structs
from openpilot.starpilot.car.toyota.gap_personality import enabled as dashboard_gap_enabled, observed_gap
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.carlog import carlog
from opendbc.car.car_helpers import get_car, interfaces
from opendbc.car.gm.distance_button import GMDistanceButtons
from opendbc.car.gm.interface import CarInterface as GMInterface
from opendbc.car.gm.profiles import profiles_supported as gm_profiles_supported
from opendbc.car.hyundai.ioniq6_handoff import (IONIQ6_LONG_PREARM_ENABLED, HandoffOutcome,
                                                build_ioniq6_hda2_long_candidate,
                                                confirm_ioniq6_prepared_takeover, restore_ioniq6_adas,
                                                finalize_ioniq6_prepublication, Ioniq6StartupKeepalive,
                                                inspect_ioniq6_long_sources)
from opendbc.car.hyundai.hyundaicanfd import CanBus as HyundaiCanBus
from opendbc.car.hyundai.ioniq6_media import Ioniq6MediaButtons
from opendbc.car.hyundai.values import CAR as HYUNDAI_CAR
from opendbc.car.interfaces import CarInterfaceBase, RadarInterfaceBase
from openpilot.selfdrive.pandad import can_capnp_to_list, can_list_to_can_capnp
from openpilot.selfdrive.car.can_callbacks import can_comm_callbacks, obd_callback
from openpilot.selfdrive.car.startup_panda import (ioniq6_panda_diagnostic_ready, stage_ioniq6_startup_readiness,
                                                  startup_diagnostic_admission, startup_panda_configured,
                                                  update_startup_state_context)
from openpilot.selfdrive.car.cruise import LOW_SPEED_CRUISE_ON_SET, SlcWheelContext, VCruiseHelper, slc_target_kph, V_CRUISE_MIN, V_CRUISE_MAX
from openpilot.starpilot.speed_limits import physical_actions as slc_physical, tesla_set_speed_card
from openpilot.starpilot.aol.intent import AolProcessFaultContext, claim_remapped_lkas, independent_axis_requested, read_settings
from openpilot.starpilot.aol.transport_pause import TransportPauseFeedback, cp_identity
from opendbc.car.honda.stock_aol import qualified as qualified_honda_stock_aol, native_observation as honda_native_observation
from opendbc.car.volkswagen.stock_aol import safety_config as volkswagen_aol_safety_config
from openpilot.starpilot.car.rivian.aol import retained_brake_lateral_intent as rivian_brake_intent_retained
from opendbc.car.tesla.preap.aol import qualified as qualified_tesla_preap
from openpilot.starpilot.car.hyundai.aol import aol_safety_config as hyundai_aol_safety_config, pending_stock_angle_arm
from openpilot.starpilot.car.hyundai.aol import retained_shared_long_cancel_intent as hkg_cancel_intent_retained
from openpilot.starpilot.car.ford.aol import (brake_pause_active as ford_brake_pause_active,
                                               awaiting_initial_request as ford_awaiting_initial_request,
                                               qualification_cycle as ford_qualification_cycle,
                                               qualified as qualified_ford_aol)
from openpilot.starpilot.car.subaru import aol as subaru_aol
from openpilot.starpilot.aol.card_native import aol_configuration
from openpilot.starpilot.aol.runtime import AXIS_MAX_AGE_NS, current_axis, current_native
from openpilot.starpilot.aol.vehicle import create_intent as create_aol_intent, native_latch_rejected, policy_for as aol_policy_for
from openpilot.starpilot.aol.wire import IntentState, encode_intent
from openpilot.starpilot.conditional_mode.manual import Button, ButtonTracker, IoniqMediaMapCache, WheelMapCache, Press, ioniq6_media_eligible
from openpilot.starpilot.longitudinal.ioniq6_start import eligible as ioniq6_long_eligible
from opendbc.car.gm.aol import qualified_gm
from openpilot.starpilot.aol.vehicle import native_bootstrap_supported
from opendbc.car.gm.values import is_bolt_present_no_acc_pedal_profile
from opendbc.car.gm.ordinary_cc import control_transport_required as gm_cc_transport_required
from openpilot.starpilot.curve_speed.status import observation as curve_observation
from openpilot.starpilot.longitudinal.toyota_output_policy import CLOCK_PAIR_MAX_SKEW_NS, clock_pair_ns
from openpilot.starpilot.longitudinal.cruise_intervals import read_cruise_intervals
from openpilot.starpilot.conditional_mode.card_input import conditional_traffic_candidate
from openpilot.starpilot.conditional_mode.runtime_settings import ConditionalSettingsOwner
from openpilot.starpilot.conditional_mode.card_settings import CardSettingsWorker
from openpilot.starpilot.feature_runtime import (requested as feature_requested, enabled as feature_enabled,
                                               slc_runtime_settings, slc_transport_capable)
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.vehicle_selection import startup_candidate
from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences
from openpilot.starpilot.controller_extensions import configure_controller, observe_controller_can, order_controller_can
from openpilot.starpilot.car.tesla import preap_card
from openpilot.starpilot.vehicle_startup import VehicleKeepalive, VehicleStartupOwner
from openpilot.starpilot.controllers.wheel_actions import LIFETIME_NS as WHEEL_ACTION_MAX_AGE_NS, WheelPublisher, key_for
from openpilot.starpilot.controllers.cruise_action import CruiseActionConsumer, eligible as cruise_action_eligible
from openpilot.starpilot.controllers.mode_actions import TOGGLE_AOL_KIND, ModeActionOwner
from openpilot.starpilot.schema_cache import get_cache, prewarm_cache_contracts, put_cache

REPLAY = "REPLAY" in os.environ

EventName = log.OnroadEvent.EventName
DISTANCE_GESTURE_KEYS = {Press.SHORT: ('DistanceButtonControl', 0),
                         Press.LONG: ('LongDistanceButtonControl', 1),
                         Press.VERY_LONG: ('VeryLongDistanceButtonControl', 2)}

# forward
carlog.addHandler(ForwardingHandler(cloudlog))


curve_press_receipt = slc_physical.curve_press_receipt


def alpha_long_requested(params, *, is_release: bool, openpilot_enabled: bool = True) -> bool:
  """Retain saved intent on release branches without granting Alpha authority."""
  return openpilot_enabled and not is_release and params.get_bool("AlphaLongitudinalEnabled")


class Car(VehicleKeepalive):
  CI: CarInterfaceBase
  RI: RadarInterfaceBase
  CP: car.CarParams
  controller_cruise_sock = None
  aol_process_fault_context = None
  curve_replay = False
  car_params_published = False

  def __init__(self, CI=None, RI: RadarInterfaceBase | None = None, startup_owner=None) -> None:
    prewarm_cache_contracts(("CarParamsCache", "CarParamsPersistent", "CarParamsPrevRoute"))
    self.can_sock = messaging.sub_sock('can', timeout=20)
    self.params = Params()
    self.slc_replay = os.getenv('SLC_REPLAY_RUNTIME') == '1' or feature_requested(self.params, 'slc')
    self.curve_replay = os.getenv('CURVE_REPLAY_RUNTIME') == '1' or feature_requested(self.params, 'curve')
    self.aol_replay = os.getenv('AOL_REPLAY_RUNTIME') == '1' or feature_requested(self.params, 'aol')
    self.conditional_replay = os.getenv('CONDITIONAL_MODE_REPLAY_RUNTIME') == '1' or feature_requested(self.params, 'conditional')
    subscribed_services = ['pandaStates', 'carControl', 'onroadEvents', 'deviceState', 'autoSteeringLearning']
    if self.params.get_bool('SubaruRedneckCruise') or self.params.get_bool('SubaruSNG'):
      subscribed_services.extend(('longitudinalPlan', 'selfdriveState'))
    if self.aol_replay:
      subscribed_services.extend(service for service in ('aolSafetyWire', 'managerState', 'aolAxisState', 'selfdriveState')
                                 if service not in subscribed_services)
    if self.slc_replay:
      subscribed_services.append('slcState')
    self.sm = messaging.SubMaster(subscribed_services, ignore_alive=['autoSteeringLearning'],
                                  ignore_valid=['autoSteeringLearning'], ignore_avg_freq=['autoSteeringLearning'])
    self.slc_cruise_event_id = 0
    self.slc_producer_session = uuid.uuid4().hex
    self.slc_receipts: list[tuple[str, object, float, float, int]] = []
    self.traffic_receipt = None
    self.traffic_event_sequence = 0
    self.switchback_receipt = None
    self.switchback_event_sequence = 0
    publish_services = ['sendcan', 'carState', 'carParams', 'carOutput', 'radarTracks', 'starpilotCarState']
    self.car_gps_publisher = CarGpsPublisher()
    publish_services.append('slcCruiseEvent')
    self.wheel_publisher = WheelPublisher(self.params)
    self.wheel_commands = ()
    if self.slc_replay:
      publish_services.append('slcDashboardObservation')
    if self.aol_replay:
      publish_services.append('aolIntentWire')
    self.pm = messaging.PubMaster(publish_services)

    self.can_rcv_cum_timeout_counter = 0

    self.CC_prev = car.CarControl.new_message()
    self.CS_prev = car.CarState.new_message()
    self.initialized_prev = False
    self.ci_initialized = False

    self.last_actuators_output = structs.CarControl.Actuators()

    self.traffic_button_tracker = ButtonTracker() if self.conditional_replay else None
    self.ioniq_media_map = IoniqMediaMapCache() if self.conditional_replay else None
    self.manual_settings_owner = ConditionalSettingsOwner(self.params) if self.conditional_replay else None
    self.ioniq6_long_prearmed = False
    self.ioniq6_readiness_staged = False
    self.ioniq6_previous_cp_saved = False
    self.ioniq6_long_pending = False
    self.ioniq6_long_selected = False
    self.ioniq6_last_preflight_at = 0.0
    self.ioniq6_panda_armed = False
    self.ioniq6_host_warmed = False
    self.ioniq6_handoff_source_floor_ns = 0
    self.ioniq6_long_lost = False
    self.ioniq6_keepalive = None
    self.ioniq6_restore_callbacks = None
    self.ioniq6_restore_bus = None
    self.ioniq6_restore_attempted = False
    self.ioniq6_init_complete = False

    self.vehicle_startup = VehicleStartupOwner(startup_owner)
    self.can_callbacks = can_comm_callbacks(self.can_sock, self.pm.sock['sendcan'])

    is_release = self.params.get_bool("IsReleaseBranch")
    openpilot_enabled_toggle = self.params.get_bool("OpenpilotEnabledToggle")
    startup_preferences = VehicleStartupPreferences.read(self.params, enabled=openpilot_enabled_toggle)

    def initialize_aol_preference(cp):
      from openpilot.starpilot.aol.defaults import enroll_missing_preference
      enroll_missing_preference(self.params, cp)
      if not self.aol_replay and feature_requested(self.params, 'aol'):
        self.aol_replay = True
        subscribed_services.extend(('aolSafetyWire', 'managerState', 'aolAxisState', 'selfdriveState'))
        self.sm = messaging.SubMaster(subscribed_services)
        self.pm.sock['aolIntentWire'] = messaging.pub_sock('aolIntentWire')

    honda_cluster_camera = None
    radar_fingerprint = None
    self.kona_radar_capture = False
    self.adas_interceptor_probe = None
    if CI is None:
      print("Waiting for CAN messages...")
      while True:
        can = messaging.recv_one_retry(self.can_sock)
        if len(can.can) > 0:
          break

      alpha_long_allowed = alpha_long_requested(self.params, is_release=is_release, openpilot_enabled=openpilot_enabled_toggle)

      cached_params = None
      cached_params_raw = get_cache(self.params, "CarParamsCache")
      if cached_params_raw is not None:
        with car.CarParams.from_bytes(cached_params_raw) as _cached_params:
          cached_params = _cached_params

      if not is_release and not REPLAY:
        from openpilot.starpilot.car.hyundai import kona_radar_test
        self.kona_radar_capture = kona_radar_test.capture_requested(self.params)

      # Camera radar selection depends on the observed bus, not a persistent CarParams field.
      camera_family = 0

      def pre_create_hook(cp, candidate, fingerprints, car_fw):
        nonlocal honda_cluster_camera, camera_family, radar_fingerprint
        radar_fingerprint = fingerprints
        if cp.brand == 'hyundai':
          from opendbc.car.hyundai.radar_interface import camera_radar_track_family
          camera_family = camera_radar_track_family(cp, fingerprints, car_fw)
        if cp.brand == 'honda':
          honda_cluster_camera = fingerprints.get(2)
        if candidate == HYUNDAI_CAR.KIA_EV6_2025 and not is_release and not REPLAY:
          from openpilot.starpilot.car.hyundai import kona_radar_test, wind_parked_test
          if wind_parked_test.requested(self.params, cp):
            self.kona_radar_capture = True
            cp = kona_radar_test.prepare_capture(cp)
            self.params.put_bool(kona_radar_test.KEY, False, block=True)
            if not self.params.get_bool(kona_radar_test.KEY):
              result = wind_parked_test.probe(*self.can_callbacks, self.startup_diagnostic_admission)
              cloudlog.event("wind_parked_test", **result)
            return cp
        if self.kona_radar_capture:
          cloudlog.event("kona_radar_test", phase="passive_capture")
          return kona_radar_test.prepare_capture(cp)
        initialize_aol_preference(cp)
        if not REPLAY and cp.brand == 'hyundai':
          from opendbc.car.hyundai.adas_drv_interceptor import InterceptorProbe, candidate as interceptor_candidate, interceptor_bus
          bus = interceptor_bus(cp, fingerprints)
          if bus is not None:
            self.adas_interceptor_probe = InterceptorProbe(bus)
            if not is_release and openpilot_enabled_toggle:
              for _ in range(5):
                can_batches = [(msg.log_mono_time_ns, msg) for msg in self.can_callbacks[0](True)]
                heartbeat = self.adas_interceptor_probe.observe(can_batches, time.monotonic_ns())
                if heartbeat is not None:
                  selected = interceptor_candidate(cp, fingerprints, heartbeat, alpha=alpha_long_allowed)
                  if selected is not None:
                    return selected
                  break
        if candidate == HYUNDAI_CAR.HYUNDAI_IONIQ_6:
          # Verify the opt-in before constructing the interface and publishing CarParams.
          eligible = alpha_long_allowed and IONIQ6_LONG_PREARM_ENABLED and not is_release and openpilot_enabled_toggle and not self.params.get_bool("IsOffroad")
          if eligible:
            self.sm.update(0)
            eligible = bool(self.sm.valid['pandaStates'] and self.sm.alive['pandaStates'] and
                            any(ps.ignitionLine or ps.ignitionCan for ps in self.sm['pandaStates']))
          long_cp = build_ioniq6_hda2_long_candidate(cp, fingerprints) if eligible else None
          if long_cp is not None:
            self.save_previous_car_params()
            self.ioniq6_previous_cp_saved = True
            self.ioniq6_readiness_staged = self.stage_ioniq6_startup_readiness(long_cp)
            if not self.ioniq6_readiness_staged:
              long_cp = None
          if long_cp is not None:
            preflight = inspect_ioniq6_long_sources(self.can_callbacks[0], ecan_bus=HyundaiCanBus(cp).ECAN)
            cloudlog.event('ioniq6_long_preflight', reason=preflight.reason)
            if preflight.source_period is None or preflight.vehicle_ready is not False:
              # READY or unknown keeps stock CarParams.
              long_cp = None
          if long_cp is not None:
            initialize_aol_preference(long_cp)
          if long_cp is not None and self.aol_replay and independent_axis_requested(read_settings(self.params)):
            # Bit 11 is AOL only inside the exact Ioniq 6 bit-15 namespace.
            # This immutable choice precedes the ECU transaction and CP publish.
            long_cp.safetyConfigs[-1].safetyParam |= 0x0800
          if long_cp is not None and not self.startup_diagnostic_admission(cp=long_cp, readiness_staged=True):
            long_cp = None
          if long_cp is None and self.ioniq6_readiness_staged:
            self.params.put_bool('ControlsReady', False, block=True)
            self.ioniq6_readiness_staged = False
          if long_cp is not None:
            self.ioniq6_restore_callbacks = self.can_callbacks
            self.ioniq6_restore_bus = HyundaiCanBus(long_cp).ECAN
          cp, self.ioniq6_long_prearmed, self.ioniq6_handoff_result = finalize_ioniq6_prepublication(
            cp, long_cp, *self.can_callbacks, enabled=eligible, is_release=is_release)
          self.ioniq6_long_selected = self.ioniq6_long_prearmed
          if not self.ioniq6_long_prearmed and self.ioniq6_readiness_staged:
            self.params.put_bool('ControlsReady', False, block=True)
            self.ioniq6_readiness_staged = False
          if self.ioniq6_long_prearmed:
            self.ioniq6_handoff_source_floor_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
            ecan_bus = HyundaiCanBus(cp).ECAN
            self.ioniq6_keepalive = Ioniq6StartupKeepalive(
              self.can_callbacks[1], lambda: restore_ioniq6_adas(*self.can_callbacks, ecan_bus=ecan_bus),
              lambda: setattr(self, 'ioniq6_long_lost', True),
              lambda restored: setattr(self, 'ioniq6_restore_attempted', True), ecan_bus=ecan_bus)
            self.ioniq6_keepalive.start()
          else:
            self.ioniq6_restore_callbacks = None
        cp = startup_preferences.prepare(cp, fingerprints=fingerprints)
        startup_requested = alpha_long_allowed
        if candidate in (HYUNDAI_CAR.KIA_CARNIVAL_2025, HYUNDAI_CAR.KIA_CARNIVAL_HEV_4TH_GEN, HYUNDAI_CAR.KIA_SORENTO_2024) and not REPLAY:
          from openpilot.starpilot.car.hyundai import carnival_startup
          cp, startup_requested = carnival_startup(cp, startup_requested, self.can_callbacks[0])
        if candidate == HYUNDAI_CAR.KIA_SORENTO_HEV_4TH_GEN and startup_requested and not REPLAY:
          from opendbc.car.hyundai.ecu_startup import stock_copy
          from opendbc.car.hyundai.radar_hda1_startup import deferred_sorento
          from openpilot.starpilot.car.hyundai import carnival_stock_hold
          if deferred_sorento(cp) and carnival_stock_hold().exists():
            cp, startup_requested = stock_copy(cp), False
        if candidate == HYUNDAI_CAR.KIA_EV6_2025:
          from openpilot.starpilot.car.hyundai.wind_parked_test import eligible as wind_eligible
          wind_available = (not is_release and not REPLAY and wind_eligible(self.params, cp))
          if wind_available:
            cp.alphaLongitudinalAvailable = True
          startup_requested = wind_available and alpha_long_allowed
        if cp.brand == 'subaru':
          from openpilot.starpilot.car.subaru.alpha_long import prepare_closed_course
          cp = prepare_closed_course(cp, alpha_long_allowed and not REPLAY)
        from openpilot.starpilot.car.ford.longitudinal_preferences import prepare_release_long as prepare_ford_release_long
        cp = prepare_ford_release_long(cp, self.params, is_release=is_release, enabled=openpilot_enabled_toggle)
        prepared = self.vehicle_startup.prepare(cp, interfaces[candidate], self.can_callbacks,
                                            requested=startup_requested,
                                            admission=self.startup_diagnostic_admission, defer_until_controls=True)
        wind_reason = getattr(self.vehicle_startup.owner, 'wind_precheck_reason', None)
        if wind_reason is not None:
          cloudlog.event("wind_alpha_long_precheck", reason=wind_reason, alpha_long=prepared.openpilotLongitudinalControl)
        return prepared

      self.CI = get_car(*self.can_callbacks, obd_callback(self.params), alpha_long_allowed, is_release, cached_params,
                        pre_create_hook=pre_create_hook,
                        forced_candidate=startup_candidate(self.params, developer_fingerprint=bool(os.getenv('FINGERPRINT'))))
      if camera_family:
        from opendbc.car.hyundai.radar_interface import RadarInterface as HyundaiRadar
        self.RI = HyundaiRadar(self.CI.CP, camera_family=camera_family)
      else:
        self.RI = interfaces[self.CI.CP.carFingerprint].RadarInterface(self.CI.CP)
      self.CP = self.CI.CP

      self.params.put_bool("FirmwareQueryDone", True, block=True)
    else:
      self.CI, self.CP = CI, CI.CP
      if RI is None:
        raise ValueError('explicit car interface requires a radar interface')
      self.RI = RI

    if os.environ.get("STARPILOT_ZEROG_SLOT") and self.CP.radarUnavailable:
      from openpilot.starpilot.software.zerog_radar import connect
      from openpilot.starpilot.zerog import ROOT
      self.zerog_radar = connect(self.CP, ROOT, radar_fingerprint)

    if (self.CP.carFingerprint == HYUNDAI_CAR.HYUNDAI_PALISADE_2023 and self.CP.openpilotLongitudinalControl and
        not self.CP.radarUnavailable and getattr(self.RI, "gv70", False)):
      self.RI.palisade_state = self.CI.CS

    self.pending_lamp_update = None if REPLAY else lamp_detection.pending_update(self.params, self.CP)
    self.volt_cc_selected = gm_cc_transport_required(self.CP)
    self.volt_cc_boot_offset_ns = None
    self.volt_cc_source_floor_ns = 0
    gm_cc_buttons = getattr(self.CI.CC, "gm_cc_buttons", False)
    gm_cc_services = (('deviceState',) if self.volt_cc_selected else ()) + (
      ('longitudinalPlan',) if gm_cc_buttons else ())
    missing_cc_services = [name for name in gm_cc_services if name not in subscribed_services]
    if missing_cc_services:
      subscribed_services.extend(missing_cc_services)
      self.sm = messaging.SubMaster(subscribed_services, ignore_alive=missing_cc_services, ignore_valid=missing_cc_services,
                                    ignore_avg_freq=missing_cc_services)

    self.CP.alternativeExperience = 0
    self.switchback_capable = ioniq6_media_eligible(self.CP)
    self.ioniq6_media = Ioniq6MediaButtons(HyundaiCanBus(self.CP).ECAN) if self.switchback_capable else None
    self.switchback_button_tracker = ButtonTracker() if self.switchback_capable else None
    self.switchback_settings_owner = ConditionalSettingsOwner(self.params) if self.switchback_capable else None
    self.gm_distance = GMDistanceButtons() if self.conditional_replay and gm_profiles_supported(self.CP) else None
    self.gm_distance_map = WheelMapCache(include_ioniq_media=False, cp=self.CP) if self.gm_distance is not None else None
    self.gm_distance_claim_tracker = ButtonTracker() if self.gm_distance is not None else None
    controller_available = self.CI.CC is not None and openpilot_enabled_toggle and not self.CP.dashcamOnly
    self.CP.passive = not controller_available or self.CP.dashcamOnly
    if self.CP.passive:
      safety_config = structs.CarParams.SafetyConfig()
      safety_config.safetyModel = structs.CarParams.SafetyModel.noOutput
      self.CP.safetyConfigs = [safety_config]

    startup_preferences.finalize(self.CP)
    from opendbc.car.gm.cancel_remap import migrate_assignments as migrate_gm_cancel_assignments
    migrate_gm_cancel_assignments(self.params, self.CP)
    startup_preferences.configure_controller(self.CI)
    self.toyota_dashboard_gap = dashboard_gap_enabled(self.CP, self.params)
    if self.toyota_dashboard_gap:
      self.CI.CS.sync_dashboard_gap = self.CI.CC.sync_dashboard_gap = True
    configure_controller(self.CI, self.params)
    from opendbc.car.toyota.prius_radar_stop import RadarStopHold, supported as prius_radar_stop_supported
    self.prius_radar_stop = RadarStopHold() if prius_radar_stop_supported(self.CP) else None
    self.prius_radar_stop_active = False
    self.vehicle_startup.configure(self.CI)
    if self.CP.brand == 'hyundai' and self.CI.CC is not None:
      from opendbc.car.hyundai.adas_drv_interceptor import InterceptorDrive, qualified as interceptor_qualified
      if interceptor_qualified(self.CP):
        self.CI.CC.interceptor = InterceptorDrive(self.CP)
      else:
        from openpilot.starpilot.car.hyundai.settings import hide_aeb_off_icon
        self.CI.CC.hide_aeb_off_icon = hide_aeb_off_icon(self.CP, self.params)

    if self.CP.secOcRequired:
      try:
        with open("/cache/params/SecOCKey") as f:
          user_key = f.readline().strip()
          from openpilot.starpilot.car.toyota.security_key import decode_key
          if decode_key(user_key) is not None:
            self.params.put("SecOCKey", user_key, block=True)
      except Exception:
        pass

      from openpilot.starpilot.car.toyota.security_key import decode_key
      secoc_key = self.params.get("SecOCKey")
      if secoc_key is not None:
        saved_secoc_key = decode_key(secoc_key)
        if saved_secoc_key is not None:
          self.CP.secOcKeyAvailable = True
          self.CI.CS.secoc_key = saved_secoc_key
          if controller_available:
            self.CI.CC.secoc_key = saved_secoc_key
        else:
          cloudlog.warning("Saved SecOC key is invalid")

    from openpilot.starpilot.car.hyundai.button_migration import migrate_lkas_default
    migrate_lkas_default(self.CP, self.params)
    self.is_metric = self.params.get_bool("IsMetric")
    self.civic_cluster = None
    if self.CP.brand == 'honda':
      from openpilot.starpilot.car.honda.cluster import configure as configure_civic_cluster
      self.civic_cluster = configure_civic_cluster(self.CP, self.params, is_release, honda_cluster_camera)
    aol_policy = aol_policy_for(self.CP)
    if aol_policy.full_axis_runtime_required and not self.aol_replay:
      self.aol_replay = True
      subscribed_services.extend(('aolSafetyWire', 'managerState', 'aolAxisState', 'selfdriveState'))
      self.sm = messaging.SubMaster(subscribed_services)
      self.pm.sock['aolIntentWire'] = messaging.pub_sock('aolIntentWire')
    initialize_aol_preference(self.CP)
    self.aol_settings = read_settings(self.params) if self.aol_replay else None
    self.aol_qualified = bool(self.aol_settings is not None and
                              (aol_policy.full_axis_runtime_required or aol_policy.physical_stalk_owner or independent_axis_requested(self.aol_settings,
                                include_auxiliary=aol_policy.intent_supported and not aol_policy.explicit_latch)) and
                              aol_policy.intent_supported and not self.CP.passive)
    self.aol_card_intent = (create_aol_intent(self.CP, self.aol_settings, aol_policy)
                            if self.aol_qualified and self.aol_settings is not None else None)
    self.distance_personality_tracker = ButtonTracker() if aol_policy.distance_personality else None
    self.aol_sequence = 0
    self.aol_process_fault_context = AolProcessFaultContext() if self.aol_replay else None
    if self.aol_qualified:
      if self.CP.brand == 'ford':
        from opendbc.car.ford.aol import aol_safety_config as ford_aol_safety_config
        config = ford_aol_safety_config(self.CP)
      else:
        config = (volkswagen_aol_safety_config(self.CP) if self.CP.brand == 'volkswagen' else
                  (hyundai_aol_safety_config(self.CP) if self.CP.brand == 'hyundai' else self.CP.safetyConfigs[0]))
      if config is None:
        raise RuntimeError('AOL requires the exact vehicle safety configuration')
      config.safetyParam |= aol_policy.safety_param_addition
      self.CP.alternativeExperience |= aol_policy.alternative_experience_addition
      if self.CP.carFingerprint == HYUNDAI_CAR.HYUNDAI_KONA_2ND_GEN and config.safetyParam == 0x0C0C and not is_release:
        from openpilot.starpilot.car.hyundai.aol import configure_kona_factory_handoff
        self.sm.update(0)
        if self.sm.valid['pandaStates'] and self.sm.alive['pandaStates']:
          configure_kona_factory_handoff(self.CP, self.sm['pandaStates'])
      if self.CP.carFingerprint == HYUNDAI_CAR.KIA_SPORTAGE_5TH_GEN and config.safetyParam == 0x82E and not is_release:
        from openpilot.starpilot.car.hyundai.aol import configure_sportage_standby
        self.sm.update(0)
        if self.sm.valid['pandaStates'] and self.sm.alive['pandaStates']:
          configure_sportage_standby(self.CP, self.sm['pandaStates'])
      if self.CP.carFingerprint == HYUNDAI_CAR.KIA_CARNIVAL_HEV_4TH_GEN and not is_release:
        from openpilot.starpilot.car.hyundai.aol import configure_carnival_main
        configure_carnival_main(self.CI, self.aol_card_intent, self.params)
    self.vehicle_startup.finalize_aol_configuration(self.CI)
    from openpilot.starpilot.car.hyundai.redneck_cruise import configure
    self.redneck_cruise = configure(self, subscribed_services)
    self.stock_slc = None
    if self.CP.brand == 'hyundai':
      from openpilot.starpilot.car.hyundai.stock_slc import configure as configure_stock_slc
      self.stock_slc = configure_stock_slc(self)
      if self.stock_slc is not None and 'controlsState' not in subscribed_services:
        subscribed_services.append('controlsState')
        self.sm = messaging.SubMaster(subscribed_services)
    self.learning_stamp_observer = None
    self.learning_send_mono_ns = self.learning_send_committed_mono_ns = 0
    self.learning_car_state_source_ns = 0
    self.learning_applied_evidence = self.learning_previous_applied_evidence = None
    self.learning_feedback_factory = None
    try:
      from openpilot.starpilot.lateral.learning_preferences import read_preference
      preference = read_preference(self.params, self.CP)
      if preference.valid and preference.enabled:
        from opendbc.car.steering_projection import install_observer
        self.learning_stamp_observer = self.record_learning_send_stamp if install_observer(self.CI) else None
        self._prepare_feedback_capture()
    except Exception:
      pass  # Optional learning setup cannot stop native startup.
    if self.aol_card_intent is not None:
      aol_configuration(self)
    self.aol_transport_feedback = TransportPauseFeedback(self.CP) if self.aol_replay else None
    if isinstance(self.CI, GMInterface) and self.CI.CC is not None and self.CI.CC.volt_sng_plan_input is not None:
      self.CI.CC.volt_sng_plan_input.boottime = self.volt_startup_keepalive() or self.CI.CS.steering_authority.enabled

    # Reserve optional transport from finalized capability, not saved admission.
    self.slc_transport_available = slc_transport_capable(self.CP, os.environ)
    if self.slc_transport_available:
      if 'slcState' not in subscribed_services:
        subscribed_services.append('slcState')
        self.sm = messaging.SubMaster(subscribed_services)
      for ignored in (self.sm.ignore_alive, self.sm.ignore_valid, self.sm.ignore_average_freq):
        if isinstance(ignored, set):
          ignored.add('slcState')
        elif 'slcState' not in ignored:
          ignored.append('slcState')
      if 'slcDashboardObservation' not in self.pm.sock:
        self.pm.sock['slcDashboardObservation'] = messaging.pub_sock('slcDashboardObservation')
    self.slc_requested_configuration = self.read_slc_configuration()
    self.slc_configuration = self.slc_requested_configuration
    self.slc_replay = self.slc_configuration[0]
    self.slc_control_enabled = self.slc_replay and self.slc_configuration[1].enabled
    self.slc_match_on_engage = self.slc_transport_available and self.read_slc_match_on_engage()
    self.slc_source_floor_ns = 0
    self.volvo_plan = None
    if self.CP.carFingerprint == 'VOLVO_V40' and self.CP.openpilotLongitudinalControl:
      from openpilot.selfdrive.controls.lib.volvo_stop_braking import V40PlanInput
      self.volvo_plan = V40PlanInput()

    # Separate display subscriber so radar loss cannot affect Card's control health checks.
    self.vw_lead_radar = (messaging.SubMaster(['radarState'])
                          if getattr(self.CI.CC, 'lead_icon', None) is not None else None)

    if not self.ioniq6_previous_cp_saved:
      self.save_previous_car_params()

    self.vehicle_startup.seal_publication()
    cp_bytes = self.CP.to_bytes()
    preap_card.install(self, cp_bytes, startup_preferences)
    from openpilot.starpilot.car.subaru.smoothing import install as install_subaru_smoothing
    install_subaru_smoothing(self.CP, cp_bytes, startup_preferences.subaru_smoothing, self.params)
    self.params.put("CarParams", cp_bytes, block=True)
    put_cache(self.params, "CarParamsCache", self.CP)
    put_cache(self.params, "CarParamsPersistent", self.CP)

    self.controller_cruise_consumer = CruiseActionConsumer()
    self.controller_aol_owner = ModeActionOwner() if self.aol_card_intent is not None else None
    self.controller_cruise_sock = (messaging.sub_sock('slcAction', conflate=False)
                                  if self.controller_aol_owner is not None or cruise_action_eligible(self.CP) else None)
    self.v_cruise_helper = VCruiseHelper(self.CP)
    self.slc_set_speed = tesla_set_speed_card.attach(self)
    self.v_cruise_helper.intervals = read_cruise_intervals(self.params, self.CP)

    self.experimental_mode = self.params.get_bool("ExperimentalMode")
    self.initial_cruise_speed = self.params.get("InitialCruiseSpeedKph", return_default=True)
    self.v_cruise_helper.low_speed_on_set = self.params.get_bool(LOW_SPEED_CRUISE_ON_SET)

    # card is driven by can recv, expected at 100Hz
    self.rk = Ratekeeper(100, print_delay_threshold=None)
    self.ioniq6_init_complete = True
    if self.ioniq6_long_prearmed and self.ioniq6_readiness_staged:
      self.ci_initialized = True

  def read_slc_configuration(self):
    settings = slc_runtime_settings(self.params, self.CP, os.environ)
    admitted = (self.slc_transport_available and not settings.errors and
                feature_enabled(self.params, self.CP, 'slc', os.environ))
    return bool(admitted), settings

  def read_slc_match_on_engage(self) -> bool:
    return read_saved(self.params, 'SLCOnEngage', 1) == (b'1', True)

  def refresh_slc_configuration(self, now_ns: int) -> None:
    configuration = getattr(self, 'slc_requested_configuration', None)
    if configuration is None or configuration == getattr(self, 'slc_configuration', None):
      return
    self.slc_configuration = configuration
    self.slc_replay = configuration[0]
    self.slc_control_enabled = self.slc_replay and configuration[1].enabled
    # Invalidate old SLC choices while keeping consumed buttons latched until release.
    self.slc_source_floor_ns = max(getattr(self, 'slc_source_floor_ns', 0), now_ns)

  def observe_distance_personality(self, CS: car.CarState, now_ns: int) -> None:
    tracker = getattr(self, 'distance_personality_tracker', None)
    if tracker is None:
      return
    for gesture in tracker.observe(CS):
      if gesture.button is not Button.DISTANCE:
        continue
      key, slot = DISTANCE_GESTURE_KEYS[gesture.press]
      try:
        raw, readable = read_saved(self.params, key, 8)
      except (OSError, TypeError, ValueError):
        raw, readable = None, False
      sampled = self.aol_card_intent.settings.distance_actions[slot] if self.aol_card_intent is not None else 0
      handled = sampled in (3, 4) or sampled == 9 and self.aol_card_intent is not None and \
        self.aol_card_intent.settings.enabled and not self.aol_card_intent.explicit_latch
      configured = readable and (raw in (b'3', b'4') or ioniq6_long_eligible(self.CP) and raw == b'5')
      if handled or configured:
        tracker.claim(gesture, now_ns, key)


  def state_update(self, *, defer_radar=False) -> tuple[car.CarState, structs.RadarDataT | None]:
    """carState update loop, driven by can"""

    can_strs = messaging.drain_sock_raw(self.can_sock, wait_for_one=True)
    can_received_ns = time.monotonic_ns()
    sonata_stock = (self.CP.carFingerprint == HYUNDAI_CAR.HYUNDAI_SONATA_HYBRID and self.CP.pcmCruise and
                    not self.CP.openpilotLongitudinalControl)
    tucson_hybrid_long = (self.CP.carFingerprint == HYUNDAI_CAR.HYUNDAI_TUCSON_HEV_2025 and
                          self.CP.openpilotLongitudinalControl and not self.CP.pcmCruise and
                          len(self.CP.safetyConfigs) == 1 and self.CP.safetyConfigs[0].safetyParam == 0x0C0E)
    if sonata_stock or tucson_hybrid_long:
      can_list = can_capnp_to_list(can_strs, include_tx_receipts=False)
    else:
      can_list = can_capnp_to_list(can_strs)

    probe = getattr(self, 'adas_interceptor_probe', None)
    if probe is not None:
      heartbeat = probe.observe(can_list, can_received_ns)
      if heartbeat is not None or can_received_ns >= probe.deadline_ns:
        self.adas_interceptor_probe = None
        if heartbeat is not None:
          cloudlog.event('hyundai_adas_interceptor_detected', bus=probe.bus, mode=heartbeat.mode,
                         protocol=heartbeat.version, features=heartbeat.features)

    if (interceptor := getattr(self.CI.CC, 'interceptor', None)) is not None:
      interceptor.observe(can_list)
    observe_controller_can(self.CI, can_list)
    preap_card.observe_can(self, can_list)
    CS = self.CI.update(can_list)
    if interceptor is not None:
      CS.stockAeb |= interceptor.emergency_active(can_received_ns, braking_only=True)
    preap_card.observe_state(self, can_list, CS)
    if getattr(self, "zerog_radar", None) is not None:
      self.zerog_can_valid = CS.canValid
    self.RI.v_ego = CS.vEgo   # the Honda Bosch-A decoder bounds a reversing coast with it
    from openpilot.starpilot.car.gm.aol import f1_conventional_lateral_owner
    cancel_boot_ns = (time.clock_gettime_ns(time.CLOCK_BOOTTIME)
                      if (getattr(self.CI.CS, 'ev6_aol_source_healthy', False) or
                          qualified_honda_stock_aol(self.CP, marked_only=True) or
                          self.CP.brand == 'volkswagen' and self.CP.openpilotLongitudinalControl or
                          self.CP.brand == 'gm' and int(self.CP.alternativeExperience) in (32, 96) and
                          (is_bolt_present_no_acc_pedal_profile(self.CP) and qualified_gm(self.CP) or
                           f1_conventional_lateral_owner(self.CP))) else 0)
    self.observe_ioniq6_long_authority(can_list, CS)
    media_owner = getattr(self, 'ioniq6_media', None)
    media_observation = media_owner.update(can_list) if media_owner is not None else None
    distance_owner = getattr(self, 'gm_distance', None)
    distance_observation = distance_owner.update(can_list) if distance_owner is not None else None

    # Direct callers run radar eagerly. The loop runs it after control publication.
    self._deferred_radar_can = can_list if defer_radar else None
    RD = None if defer_radar else self.radar_update(can_list)

    self.sm.update(0)

    self.update_vehicle_state_context(CS)

    can_rcv_valid = len(can_strs) > 0

    if not can_rcv_valid:
      self.can_rcv_cum_timeout_counter += 1

    if can_rcv_valid and REPLAY:
      self.can_log_mono_time = messaging.log_from_bytes(can_strs[0]).logMonoTime

    self.slc_receipts = []
    now_ns = int(self.can_log_mono_time) if REPLAY and hasattr(self, 'can_log_mono_time') else time.monotonic_ns()
    settings_worker = getattr(self, 'conditional_settings_worker', None)
    if settings_worker is not None:
      settings_worker.adopt()
    self._aol_can_observation = (CS, can_received_ns,
                                 max((stamp for stamp, _ in can_list), default=0), cancel_boot_ns)
    self.refresh_slc_configuration(now_ns)
    evidence = getattr(self.CI.CS, 'dashboard_limit', None) if self.slc_replay else None
    observation = evidence.observation if evidence is not None else None
    floor_ns = getattr(self, 'slc_source_floor_ns', 0)
    if (observation is not None and floor_ns and
        (observation.observed_ns <= floor_ns or int(self.sm.logMonoTime['slcState']) <= floor_ns or
         int(self.sm['slcState'].frameMonoTime) <= floor_ns)):
      observation = None
    control_log_ns = int(self.sm.logMonoTime['carControl'])
    host_enabled = bool(
      CS.canValid and not CS.canTimeout and
      self.CC_prev.enabled and
      self.sm.valid['carControl'] and self.sm.alive['carControl'] and
      0 < control_log_ns <= now_ns and now_ns - control_log_ns <= slc_physical.STATE_MAX_AGE_NS and
      self.sm['carControl'].enabled)
    host_control_enabled = bool(self.CP.openpilotLongitudinalControl and not self.CP.pcmCruise and host_enabled)
    host_long_active = bool(self.CP.openpilotLongitudinalControl and host_enabled and self.sm['carControl'].longActive)
    slc_long_active = bool(getattr(self, 'slc_control_enabled', self.slc_replay) and self.CP.openpilotLongitudinalControl and
                           host_enabled and (self.sm['carControl'].longActive or CS.gasPressed))
    pending = None
    if self.slc_replay:
      pending = slc_physical.pending_confirmation(
        self.sm, now_ns, long_active=slc_long_active, after_ns=floor_ns)
    wheel_context = None
    slc_settings = getattr(self, 'slc_configuration', (False, None))[1]
    cruise_helper = self.v_cruise_helper
    if (self.slc_replay and getattr(slc_settings, 'wheel_override', False) and host_long_active and can_rcv_valid and
        not self.CP.pcmCruise and pending is None and (cruise_helper.slc_wheel_press is not None or len(CS.buttonEvents) > 0) and
        not (CS.brakePressed or CS.gasPressed or CS.standstill or CS.cruiseState.standstill)):
      wheel_context = slc_physical.wheel_override_context(self.sm, now_ns, after_ns=floor_ns,
        selected_kph=cruise_helper.v_cruise_kph, is_metric=self.is_metric)
    stop = slc_physical.accepted_target(self.sm, now_ns, after_ns=floor_ns) if self.slc_replay else None
    cruise_helper.slc_stop_kph = slc_target_kph(stop, self.is_metric) if stop is not None else None
    self.update_cruise_speed(CS, pending, wheel_context=wheel_context)
    controller_aol_toggle = False
    if self.controller_cruise_sock is not None:
      for _ in range(8):
        request = messaging.recv_one_or_none(self.controller_cruise_sock)
        if request is None:
          break
        if str(request.slcAction.kind) == TOGGLE_AOL_KIND:
          if (self.controller_aol_owner is not None and self.aol_card_intent is not None and can_rcv_valid and
              self.aol_card_intent.settings.enabled and not self.params.get_bool("SafeMode")):
            controller_aol_toggle |= self.controller_aol_owner.update(
              request, self.sm, self.CP, now_ns=time.monotonic_ns() if not REPLAY else now_ns, car_state=CS)
          continue
        self.controller_cruise_consumer.apply(request, self.CP, CS, self.sm, self.v_cruise_helper,
                                             now_ns=now_ns, is_metric=self.is_metric, slc_pending=pending,
                                             enabled=bool((host_control_enabled or cruise_helper.tesla_set_speed and host_enabled) and
                                                          can_rcv_valid and not self.params.get_bool("SafeMode")))
    if getattr(cruise_helper, 'tesla_set_speed', False):
      tesla_set_speed_card.apply_driver_steps(self, CS, enabled=bool(host_enabled and can_rcv_valid))
    if self.slc_replay:
      self.apply_slc_adopt(now_ns, host_control_enabled=host_control_enabled, after_ns=floor_ns)
    consumed = self.v_cruise_helper.slc_consumed_button
    if self.aol_card_intent is not None:
      if self.aol_process_fault_context is None:
        self.aol_process_fault_context = AolProcessFaultContext()
      self.aol_process_fault_context.observe(self.sm, now_ns)
      feedback = getattr(self, 'aol_transport_feedback', None)
      if feedback is None:
        feedback = self.aol_transport_feedback = TransportPauseFeedback(self.CP)
      cancel_source_ns = self.aol_cancel_source(CS, now_ns)
      brake_source_ns = self.aol_honda_brake_source(CS, now_ns)
      gm_withdrawal_source_ns = self.aol_gm_withdrawal_source(CS, now_ns)
      hkg_cancel_retained = hkg_cancel_intent_retained(self.CP, CS, self.sm, feedback,
        self.aol_card_intent, cancel_source_ns=cancel_source_ns, now_ns=now_ns,
        producer=getattr(self, 'slc_producer_session', ''))
      if hkg_cancel_retained and not feedback.longitudinal_cancel_ns:
        # Latch the verified CANCEL/FULL join once. Held samples renew no deadlines.
        if cancel_source_ns > feedback.last_cancel_source_ns:
          feedback.longitudinal_cancel_ns = cancel_source_ns
          feedback.last_cancel_source_ns = cancel_source_ns
      rivian_brake_retained = rivian_brake_intent_retained(self.CP, CS, self.sm, feedback,
        self.aol_card_intent, now_ns=now_ns, producer=self.slc_producer_session)
      angle_arm_pending = pending_stock_angle_arm(self.CP, CS, self.sm, self.aol_card_intent,
        now_ns=now_ns, producer=self.slc_producer_session,
        acknowledged_arm_ns=getattr(self, '_angle_aol_acknowledged_arm_ns', 0))
      ford_initial_wait = bool(not feedback.ever_lateral_active and
        self.aol_card_intent.allowed_latch and qualified_ford_aol(self.CP, marked_only=True) and
        ford_awaiting_initial_request(self.CP, CS, self.sm,
          current_native(self.sm, self.CP, now_ns=now_ns, axis_session_id=self.aol_axis_session()),
          feedback, self.aol_card_intent, now_ns=now_ns, producer=self.slc_producer_session))
      from openpilot.starpilot.car.volkswagen.aol import awaiting_initial_request as volkswagen_initial_request
      volkswagen_initial_wait = self.CP.brand == 'volkswagen' and volkswagen_initial_request(
        self.CP, CS, self.sm,
        current_native(self.sm, self.CP, now_ns=now_ns, axis_session_id=self.aol_axis_session()),
        feedback, self.aol_card_intent, now_ns=now_ns,
        producer=getattr(self, 'slc_producer_session', ''))
      transport_reset = not (hkg_cancel_retained or rivian_brake_retained or angle_arm_pending or
        ford_initial_wait or volkswagen_initial_wait) and feedback.observe(
        self.sm, self.CP, CS, now_ns,
        latched=self.aol_card_intent.allowed_latch, cancel_source_ns=cancel_source_ns,
        brake_source_ns=brake_source_ns,
        gm_withdrawal_source_ns=gm_withdrawal_source_ns,
        intent_producer_session=getattr(self, 'slc_producer_session', ''),
        main_arm_ns=(getattr(self.aol_card_intent, 'main_arm_ns', 0) or
          getattr(self.aol_card_intent, 'physical_arm_ns', 0)),
        startup_calibration_pending=getattr(self.aol_card_intent, 'startup_calibration_pending', False),
        intent_paused=(getattr(self.aol_card_intent, 'pause_lateral', False) or
          ford_brake_pause_active(self.CP, CS, self.aol_settings) or
          self.CP.brand == 'volkswagen' and CS.canValid and not CS.canTimeout and
          not CS.steerFaultPermanent and (CS.gearShifter == car.CarState.GearShifter.reverse or
          getattr(self.aol_card_intent, 'reverse_pause', False))))
      fault_active = True if transport_reset else None
      event_ns = int(self.sm.logMonoTime['onroadEvents'])
      if (getattr(self.aol_card_intent, 'requires_fault_observation', self.aol_card_intent.explicit_latch) and
          self.sm.updated['onroadEvents'] and
          self.sm.valid['onroadEvents'] and 0 < event_ns <= now_ns and now_ns - event_ns <= 1_500_000_000):
        # Reuse only this call's healthy observation; fault/physical paths reobserve.
        reuse_transport = rivian_brake_retained or bool(not transport_reset and not cancel_source_ns and not brake_source_ns and
          not gm_withdrawal_source_ns and CS.canValid and not CS.canTimeout and
          not CS.steerFaultTemporary and not CS.steerFaultPermanent and not CS.accFaulted and
          feedback.signature is not None and feedback.signature[5] == 'none' and
          not feedback.source_retention_started_ns and not feedback.longitudinal_cancel_ns and
          not feedback.honda_brake_ns and not feedback.gm_withdrawal_ns and not feedback.failed and not feedback.paused and
          not feedback.pending_event and not feedback.awaiting and not feedback.qualified and
          not feedback.retention_started_ns and not feedback.retention_qualified and not feedback.retention_pending and
          not any(e.immediateDisable or e.softDisable or e.userDisable for e in self.sm['onroadEvents']))
        fault_active = transport_reset or self.aol_disarming_fault(CS, event_ns, now_ns,
          transport_observed_healthy=reuse_transport or angle_arm_pending or ford_initial_wait or volkswagen_initial_wait)
      _, owners, handlers = aol_configuration(self)
      angle_aol, ford_aol, honda_aol, mazda_aol, preap_aol, volkswagen_aol, rivian_aol = owners
      permission_owner = handlers is not None
      angle_panda_ready = not permission_owner or self.startup_panda_configured()
      native = (
        current_native(self.sm, self.CP, now_ns=now_ns, axis_session_id=self.aol_axis_session() if permission_owner else None)
        if self.aol_card_intent.explicit_latch and (permission_owner or self.sm.updated['aolSafetyWire'])
        else None
      )
      honda_eps_pending = bool(honda_aol and not transport_reset and native is not None and
        getattr(self.aol_transport_feedback, 'honda_eps_retained_native_ns', 0) == int(native.observedMonoTime))
      native_reset = False
      if handlers is not None:
        observe, restrict = handlers
        preap_observation = {}
        if preap_aol:
          cancel_stamp = int(self.CI.CS.preap.cancel_echo_stamp_ns)
          if cancel_stamp > getattr(self, '_preap_cancel_echo_stamp_ns', 0):
            self._preap_cancel_echo_stamp_ns = cancel_stamp
            self._preap_cancel_echo_pending_ns = now_ns
          preap_observation['pending_cancel_ns'] = getattr(self, '_preap_cancel_echo_pending_ns', 0)
        pending_since, lost, native_reset = observe(
          native,
          latched=self.aol_card_intent.allowed_latch,
          panda_ready=angle_panda_ready,
          restricted=(honda_eps_pending or getattr(self.aol_transport_feedback, 'ordinary_warning_qualified', False) or
            ford_initial_wait and not self.sm['aolAxisState'].desiredLateral or
            restrict(self.CP, CS) or
            ((angle_aol or ford_aol or mazda_aol or preap_aol or rivian_aol) and self.aol_card_intent.pause_lateral) or
            (angle_aol and self.aol_settings is not None and CS.brakePressed and
             not CS.standstill and CS.vEgo < self.aol_settings.pause_brake_mps) or
            ford_brake_pause_active(self.CP, CS, self.aol_settings) or
            (volkswagen_aol and (self.aol_card_intent.pause_lateral or
            (CS.brakePressed and (not CS.standstill) and (CS.vEgo < self.aol_card_intent.settings.pause_brake_mps))))),
          now_ns=now_ns,
          pending_since_ns=getattr(self, '_angle_aol_pending_since_ns', 0),
          **preap_observation,
        )
        if (preap_aol and native is not None and preap_observation['pending_cancel_ns'] and
            native.observedMonoTime >= preap_observation['pending_cancel_ns']):
          self._preap_cancel_echo_pending_ns = 0
        self._angle_aol_pending_since_ns = pending_since
        if lost:
          fault_active = True
      if (angle_aol and native is not None and native.requestedLateral and native.lateralAllowed and
          0 < self.aol_card_intent.physical_arm_ns <= native.observedMonoTime):
        self._angle_aol_acknowledged_arm_ns = self.aol_card_intent.physical_arm_ns
      subaru_braked_main_pending = bool(self.CP.brand == 'subaru' and not transport_reset and native is not None and
        getattr(self.aol_transport_feedback, 'subaru_main_retained_native_ns', 0) == int(native.observedMonoTime))
      volkswagen_reverse_pending = bool(volkswagen_aol and not transport_reset and native is not None and
        getattr(self.aol_transport_feedback, 'volkswagen_reverse_retained_native_ns', 0) == int(native.observedMonoTime))
      paddle_denial = getattr(getattr(self, 'aol_transport_feedback', None), 'subaru_paddle_denial', None)
      subaru_paddle_pending = bool(paddle_denial and not transport_reset and native is not None and
                                  paddle_denial[0] == int(native.observedMonoTime))
      mazda_restriction_pending = bool(mazda_aol and not transport_reset and native is not None and
        getattr(self.aol_transport_feedback, 'mazda_restriction_native_ns', 0) == int(native.observedMonoTime))
      tesla_brake_pending = bool(not transport_reset and native is not None and
        getattr(feedback, 'tesla_brake_native_ns', 0) == int(native.observedMonoTime))
      pe_stop_pending = bool(not transport_reset and native is not None and
        getattr(feedback, 'pe_stop_pending', False) and feedback.pe_stopped_native == native)
      rejected = native_reset or (not pe_stop_pending and not tesla_brake_pending and not angle_arm_pending and
        not subaru_braked_main_pending and not subaru_paddle_pending and
        not volkswagen_initial_wait and not volkswagen_reverse_pending and not honda_eps_pending and not mazda_restriction_pending and
        native_latch_rejected(self.CP, native, state=CS if angle_panda_ready else None))
      rejection_ns = now_ns if native_reset else int(native.observedMonoTime) if rejected and native is not None else 0
      observe_physical = getattr(self.aol_card_intent, 'observe_physical_samples', None)
      if observe_physical is not None:
        observe_physical(self.CI.CS, now_ns=now_ns)
      startup_readiness = getattr(self.aol_card_intent, 'observe_startup_readiness', None)
      if startup_readiness is not None:
        startup_readiness(self.sm, CS, native=native, panda_ready=angle_panda_ready,
                          now_ns=now_ns, producer=self.slc_producer_session)
      if hasattr(self.aol_card_intent, 'observe_vehicle_state'):
        self.aol_card_intent.observe_vehicle_state(self.CI.CS)
      consumed_buttons = claim_remapped_lkas(self.params, self.aol_settings, CS)
      self.aol_card_intent.update(CS, consumed_buttons=consumed_buttons, fault_active=fault_active, now_ns=now_ns, native_rejection_ns=rejection_ns,
                                  standard_enabled=(host_enabled if getattr(self.aol_card_intent, 'observe_stock_engagement', False)
                                                    else host_control_enabled))
      # AOL activity cannot prove ordinary engagement.
      engagement_ns = int(self.sm.logMonoTime.get('selfdriveState', 0))
      engagement_seen = self.sm.seen.get('selfdriveState', False)
      engagement = self.sm['selfdriveState'] if engagement_seen else None
      self.aol_card_intent.observe_full_engagement(
        CS, enabled=bool(engagement is not None and engagement.enabled),
        active=bool(engagement is not None and engagement.active), source_ns=engagement_ns,
        now_ns=now_ns, fault_active=fault_active, native_rejection_ns=rejection_ns,
        observation_valid=bool(engagement_seen and self.sm.valid['selfdriveState'] and self.sm.alive['selfdriveState'] and
          0 < engagement_ns <= now_ns and now_ns - engagement_ns <= AXIS_MAX_AGE_NS))
    if self.aol_card_intent is not None:
      self.aol_card_intent.update_auxiliary(CS, media=media_observation,
        media_eligible=ioniq6_media_eligible(self.CP), fault_active=fault_active)
      self.observe_aol_calibration(CS, now_ns,
        host_enabled if getattr(self.aol_card_intent, 'observe_stock_engagement', False) else host_control_enabled)
      if controller_aol_toggle:
        applied = self.aol_card_intent.toggle_aol_from_controller(CS, standard_enabled=host_enabled, now_ns=now_ns,
                                                                  fault_active=fault_active, native_rejection_ns=rejection_ns)
        cloudlog.event('controller_aol_intent', applied=applied)
      if self.CP.brand == 'subaru':
        from openpilot.starpilot.car.subaru.paused_intent import observe_stopped_can
        observe_stopped_can(self, CS, now_ns, fault_active=fault_active,
                            veto=host_enabled or host_control_enabled or controller_aol_toggle or rejection_ns or cancel_source_ns)
      if preap_aol:
        self.CI.CS.preap_lateral_authorized = preap_card.lateral_authorized(
          CS, self.CI.CS.preap.engagement, self.aol_card_intent, native, host_enabled, fault_active)
    if self.CP.carFingerprint == HYUNDAI_CAR.HYUNDAI_KONA_2ND_GEN:
      self.CI.CS.kona_lateral_armed = bool(self.aol_qualified and self.aol_card_intent is not None and
                                           not fault_active and self.aol_card_intent.output(CS)[0])
    self.observe_distance_personality(CS, now_ns)
    gm_claim = getattr(self, 'gm_distance_claim_tracker', None)
    if gm_claim is not None:
      gm_claim.observe(CS)
    self.traffic_receipt = None
    if (self.conditional_replay and (not REPLAY or hasattr(self, 'can_log_mono_time')) and
        self.manual_settings_owner is not None):
      shared_media_map = (self.ioniq_media_map.sample(self.params, media_observation, now_ns)
                          if self.ioniq_media_map is not None and ioniq6_media_eligible(self.CP) else None)
      shared_media_captured = self.ioniq_media_map is not None and ioniq6_media_eligible(self.CP)
      gm_buttons = (self.gm_distance_map.sample(self.params, distance_observation, now_ns)
                    if distance_owner is not None and self.gm_distance_map is not None else None)
      if self.traffic_button_tracker is not None:
        self.traffic_receipt = conditional_traffic_candidate(
          CS, self.traffic_button_tracker, self.params, self.manual_settings_owner,
          self.CP, self.sm, now_ns=now_ns, media=media_observation,
          media_buttons=gm_buttons if distance_owner is not None else shared_media_map,
          media_map_captured=distance_owner is not None or shared_media_captured, distance=distance_observation)
        if self.traffic_receipt is not None and self.traffic_receipt[0] and distance_owner is not None and gm_claim is not None:
          gm_claim.claim(self.traffic_receipt[1], self.traffic_receipt[2], self.traffic_receipt[3])
    self.switchback_receipt = None
    if self.switchback_button_tracker is not None and self.switchback_settings_owner is not None:
      media_map = getattr(self, 'ioniq_media_map', None)
      map_current = media_map is not None and media_map.checked_ns == now_ns
      self.switchback_receipt = conditional_traffic_candidate(
        CS, self.switchback_button_tracker, self.params, self.switchback_settings_owner,
        self.CP, self.sm, now_ns=now_ns, media=media_observation, action=7,
        media_buttons=media_map.buttons if map_current else None, media_map_captured=map_current)
    if consumed is not None:
      self.slc_receipts.append(('confirmationAccept' if consumed.button == 'accel' else 'confirmationReject',
                                consumed, 0.0, 0.0, now_ns))
    curve_receipt = curve_press_receipt(CS, self.v_cruise_helper, self.sm, curve_replay=self.curve_replay,
                                        slc_replay=self.slc_replay, host_long_active=host_long_active, observed_ns=now_ns)
    if curve_receipt is not None:
      self.slc_receipts.append(curve_receipt)
    tesla_set_speed_card.apply_commands(self, CS, observation, now_ns, long_active=slc_long_active, after_ns=floor_ns)
    blocked_keys = set()
    for receipt in (self.traffic_receipt, self.switchback_receipt):
      if receipt is not None and receipt[0] and receipt[1] is not None:
        blocked_keys.add(key_for(receipt[1]))
    self.wheel_commands = self.wheel_publisher.observe(
      self.params, self.CP, CS, now_ns=now_ns, drive_id=int(self.sm['deviceState'].startedMonoTime),
      media=media_observation, blocked_keys=blocked_keys)
    # TODO: mirror the carState.cruiseState struct?
    CS.vCruise = float(self.v_cruise_helper.v_cruise_kph)
    CS.vCruiseCluster = float(self.v_cruise_helper.v_cruise_cluster_kph)
    pacifica_eco = getattr(self.CI.CC, 'pacifica_eco', None)
    if pacifica_eco is not None and pacifica_eco.max_speed_mph is not None and CS.cruiseState.enabled:
      eco_max_kph = float(pacifica_eco.max_speed_mph * CV.MPH_TO_KPH)
      CS.vCruise = eco_max_kph
      CS.vCruiseCluster = eco_max_kph

    return CS, RD

  def apply_slc_adopt(self, now_ns: int, *, host_control_enabled: bool, after_ns: int = 0) -> None:
    pending = getattr(self, 'slc_wheel_adopt', None)
    if pending is None:
      return
    wheel_ns, selected_kph = pending
    helper = self.v_cruise_helper
    if (not after_ns < wheel_ns <= now_ns <= wheel_ns + WHEEL_ACTION_MAX_AGE_NS or
        not host_control_enabled or not self.slc_control_enabled or
        not helper.v_cruise_initialized or helper.v_cruise_kph != selected_kph or any(helper.button_timers.values())):
      self.slc_wheel_adopt = None
      return
    target = slc_physical.adopted_target(self.sm, now_ns, wheel_ns=wheel_ns)
    if target is not None:
      self.slc_wheel_adopt = None
      helper.apply_slc_target(target, self.is_metric)

  def update_cruise_speed(self, CS, pending=None, *, wheel_context: SlcWheelContext | None = None):
    self.v_cruise_helper.update_v_cruise(CS, self.sm['carControl'].enabled, self.is_metric, pending,
                                       slc_enabled=getattr(self, 'slc_control_enabled', getattr(self, 'slc_replay', False)),
                                       wheel_context=wheel_context)
    redneck_cruise = getattr(self, 'redneck_cruise', None)
    if redneck_cruise is not None and (self.slc_match_on_engage or redneck_cruise.set_match_ns):
      now_ns = int(self.can_log_mono_time) if REPLAY and hasattr(self, 'can_log_mono_time') else time.monotonic_ns()
      redneck_cruise.match_limit_on_set(self, CS, now_ns)
    if self.sm['carControl'].enabled and not self.CC_prev.enabled:
      target, initial = None, None
      now_ns = int(self.can_log_mono_time) if REPLAY and hasattr(self, 'can_log_mono_time') else time.monotonic_ns()
      rule = tesla_set_speed_card.rule(self)
      if ((rule or getattr(self, 'slc_match_on_engage', False) and not self.CP.pcmCruise) and
          getattr(self, 'slc_control_enabled', False) and self.CP.openpilotLongitudinalControl and
          CS.canValid and not CS.canTimeout and CS.cruiseState.available and
          self.sm.valid['carControl'] and self.sm.alive['carControl'] and
          0 < int(self.sm.logMonoTime['carControl']) <= now_ns and
          now_ns - int(self.sm.logMonoTime['carControl']) <= slc_physical.STATE_MAX_AGE_NS):
        long_requested = self.sm['carControl'].longActive or CS.gasPressed
        if not long_requested and 'aolAxisState' in self.sm.logMonoTime:
          # AOL can acknowledge the request before longitudinal actuators become active.
          axis = current_axis(self.sm, now_ns=now_ns)
          long_requested = axis is not None and axis.nativeAcknowledged and axis.desiredLongitudinal
        if long_requested:
          evidence = getattr(self.CI.CS, 'dashboard_limit', None)
          target, initial = slc_physical.engagement_target(
            self.sm, evidence.observation if evidence is not None else None, self.slc_producer_session,
            now_ns, after_ns=getattr(self, 'slc_source_floor_ns', 0), current_only=rule)
      adopted = self.v_cruise_helper.initialize_v_cruise(
        self.CS_prev, self.experimental_mode, resume=self.vehicle_startup.consume_cruise_resume(), initial_speed=self.initial_cruise_speed,
        slc_target_mps=target, is_metric=self.is_metric)
      if adopted and initial is not None:
        self.slc_receipts.append(('engagementAdopt', initial, 0.0, float(self.v_cruise_helper.v_cruise_kph / 3.6), now_ns))
    # Pre-AP uses carstate's +1/+5 detents. Generic buttons cannot distinguish them.
    if (self.CP.brand == 'tesla' and self.CP.carFingerprint == 'TESLA_MODEL_S_PREAP' and
        self.CP.openpilotLongitudinalControl and not self.CP.pcmCruise and CS.cruiseState.available and CS.cruiseState.enabled):
      preap_kph = float(CS.cruiseState.speed) * 3.6
      if preap_kph == preap_kph and preap_kph > 0.:
        helper = self.v_cruise_helper
        preap_kph = min(max(preap_kph, V_CRUISE_MIN), V_CRUISE_MAX)
        helper.v_cruise_kph = preap_kph
        helper.v_cruise_cluster_kph = preap_kph

  def aol_cancel_source(self, CS, now_ns: int) -> int:
    """Bind Cancel to this parsed CAN batch and its local monotonic receipt."""
    observation = getattr(self, '_aol_can_observation', None)
    if self.CP.brand == 'volkswagen':
      from opendbc.car import Bus
      from openpilot.starpilot.car.volkswagen.aol import cancel_source
      return cancel_source(self.CP, CS, self.CI.can_parsers[Bus.pt], observation, now_ns)
    if getattr(getattr(self, 'CP', None), 'brand', '') == 'honda' and qualified_honda_stock_aol(self.CP, marked_only=True):
      from opendbc.car import Bus
      parser = self.CI.can_parsers[Bus.pt]
      stamp = int(parser.ts_nanos.get('SCM_BUTTONS', {}).get('CRUISE_BUTTONS', 0))
      if observation is None or observation[0] is not CS:
        return 0
      _, received_ns, can_source_ns, boot_ns = observation
      if (parser.vl.get('SCM_BUTTONS', {}).get('CRUISE_BUTTONS') != 2 or
          not any(e.type == structs.CarState.ButtonEvent.Type.cancel and e.pressed for e in CS.buttonEvents) or
          not 0 < received_ns <= now_ns or now_ns - received_ns > 30_000_000 or
          not 0 < stamp <= can_source_ns <= boot_ns or boot_ns - stamp > 30_000_000 or
          can_source_ns - stamp > 30_000_000):
        return 0
      return received_ns
    from opendbc.car.hyundai.values import Buttons
    state = getattr(getattr(self, 'CI', None), 'CS', None)
    observation = getattr(self, '_aol_can_observation', None)
    if (state is None or observation is None or observation[0] is not CS or
        not getattr(state, 'ev6_aol_source_healthy', False)):
      return 0
    _, received_ns, can_source_ns, boot_ns = observation
    stamp = int(state.ev6_aol_sample_stamp_ns)
    # Compare parser and CAN producer clocks. Retain intent on local MONOTONIC time.
    if (not 0 < received_ns <= now_ns or now_ns - received_ns > 30_000_000 or
        not 0 < stamp <= can_source_ns <= boot_ns or
        boot_ns - stamp > min(int(state.ev6_aol_timeout_ns), 30_000_000) or
        can_source_ns - stamp > min(int(state.ev6_aol_timeout_ns), 30_000_000) or
        not any(e.type == structs.CarState.ButtonEvent.Type.cancel and e.pressed for e in CS.buttonEvents) or
        not any(cruise == Buttons.CANCEL for _, _, cruise in state.ev6_aol_samples)):
      return 0
    return received_ns

  def aol_honda_brake_source(self, CS, now_ns: int) -> int:
    observation = getattr(self, '_aol_can_observation', None)
    if (not CS.brakePressed or not qualified_honda_stock_aol(self.CP, marked_only=True) or
        observation is None or observation[0] is not CS):
      return 0
    from opendbc.car import Bus
    from opendbc.car.honda.values import HondaFlags
    parser = self.CI.can_parsers[Bus.pt]
    message = 'BRAKE_MODULE' if self.CP.flags & HondaFlags.BOSCH_ALT_BRAKE else 'POWERTRAIN_DATA'
    signals = parser.vl.get(message, {})
    # Match the real parser's applied-brake or two-sample switch decision.
    brake = bool(signals.get('BRAKE_PRESSED', 0) or message == 'POWERTRAIN_DATA' and
                 signals.get('BRAKE_SWITCH', 0) and self.CI.CS.brake_switch_active)
    stamp = int(parser.ts_nanos.get(message, {}).get('BRAKE_PRESSED', 0))
    _, received_ns, can_source_ns, boot_ns = observation
    # CANParser/CAN batch use BOOTTIME; retain the original MONOTONIC receipt.
    if (not brake or not 0 < received_ns <= now_ns or now_ns - received_ns > 30_000_000 or
        not 0 < stamp <= can_source_ns <= boot_ns or boot_ns - stamp > 30_000_000 or
        can_source_ns - stamp > 30_000_000):
      return 0
    return received_ns

  def aol_gm_withdrawal_source(self, CS, now_ns: int) -> int:
    if self.CP.brand != 'gm':
      return 0
    from opendbc.car import Bus
    from openpilot.starpilot.car.gm.aol import physical_longitudinal_withdrawal_source
    parser = getattr(getattr(self, 'CI', None), 'can_parsers', {}).get(Bus.pt)
    return physical_longitudinal_withdrawal_source(self.CP, CS, parser,
      getattr(self, '_aol_can_observation', None), now_ns)

  def aol_disarming_fault(self, CS, event_ns: int, now_ns: int, *, transport_observed_healthy=False) -> bool:
    if not aol_configuration(self)[0].intent_supported:
      return True
    from openpilot.starpilot.aol.vehicle import intent_disarming_fault
    feedback = getattr(self, 'aol_transport_feedback', None)
    if feedback is None:
      feedback = self.aol_transport_feedback = TransportPauseFeedback(self.CP)
    if not transport_observed_healthy:
      cancel_source_ns = self.aol_cancel_source(CS, now_ns)
      hkg_cancel_retained = hkg_cancel_intent_retained(self.CP, CS, self.sm, feedback,
        self.aol_card_intent, cancel_source_ns=cancel_source_ns, now_ns=now_ns,
        producer=getattr(self, 'slc_producer_session', ''))
      if not hkg_cancel_retained and feedback.observe(self.sm, self.CP, CS, now_ns,
          latched=getattr(getattr(self, 'aol_card_intent', None), 'allowed_latch', True),
          cancel_source_ns=cancel_source_ns, brake_source_ns=self.aol_honda_brake_source(CS, now_ns),
          gm_withdrawal_source_ns=self.aol_gm_withdrawal_source(CS, now_ns),
          intent_producer_session=getattr(self, 'slc_producer_session', ''),
          main_arm_ns=(getattr(self.aol_card_intent, 'main_arm_ns', 0) or
            getattr(self.aol_card_intent, 'physical_arm_ns', 0)),
          startup_calibration_pending=getattr(self.aol_card_intent, 'startup_calibration_pending', False),
          intent_paused=(getattr(self.aol_card_intent, 'pause_lateral', False) or
            ford_brake_pause_active(self.CP, CS, self.aol_settings) or
            self.CP.brand == 'volkswagen' and CS.canValid and not CS.canTimeout and
            not CS.steerFaultPermanent and (CS.gearShifter == car.CarState.GearShifter.reverse or
            getattr(self.aol_card_intent, 'reverse_pause', False)))):
        return True
    events = self.sm['onroadEvents']
    if feedback.retention_qualified or feedback.retention_pending:
      from openpilot.starpilot.aol.transport_pause import AVAILABILITY_EVENTS
      events = [event for event in events if not
                (event.name in AVAILABILITY_EVENTS and event.softDisable and not event.immediateDisable)]
    if getattr(feedback, 'temporary_host_qualified', False):
      events = [event for event in events if not (event.name in
                (log.OnroadEvent.EventName.locationdTemporaryError, log.OnroadEvent.EventName.commIssue) and
                event.softDisable and not event.immediateDisable)]
    intent = self.aol_card_intent
    fault_context = self.aol_process_fault_context
    return intent_disarming_fault(self.CP, events, CS,
      startup_calibration_pending=bool(intent is not None and getattr(intent, 'startup_calibration_pending', False) and
        intent.settings.enabled and intent.main_action != 9),
      temporary_ui_process_failure=fault_context is not None and fault_context.temporary_ui_failure(event_ns, now_ns),
      temporary_selfdrive_lagging=True,
      temporary_source_pause=(feedback.qualified or feedback.awaiting))

  def aol_honda_native_observation(self, native, *, latched, panda_ready, restricted, now_ns, pending_since_ns):
    acknowledged = getattr(self, '_honda_aol_acknowledgment', None)
    key = None
    host_requested = False
    if native is not None and qualified_honda_stock_aol(self.CP, marked_only=True):
      key = (cp_identity(self.CP), str(native.axisSessionId), str(native.pandaSerial),
             tuple((p.hardwareSerial, p.safetyModel, p.safetyParam) for p in native.pandaInventory))
      try:
        axis = current_axis(self.sm, now_ns=now_ns)
        feedback = self.aol_transport_feedback
        # Earlier OFF cannot revoke a newer request. Unmatched denial still times out.
        host_requested = bool(feedback is not None and axis is not None and axis.sessionId == native.axisSessionId and
          axis.observedMonoTime == self.sm.logMonoTime['aolAxisState'] and
          axis.validUntilMonoTime == axis.observedMonoTime + AXIS_MAX_AGE_NS and
          axis.faultSessionId == axis.sessionId and str(axis.faultReason) == 'none' and
          self.sm.seen['onroadEvents'] and self.sm.valid['onroadEvents'] and self.sm.alive['onroadEvents'] and
          0 < axis.faultEventMonoTime == self.sm.logMonoTime['onroadEvents'] <= axis.observedMonoTime and
          now_ns - axis.faultEventMonoTime <= 1_500_000_000 and
          not any(event.immediateDisable or event.softDisable for event in self.sm['onroadEvents']) and
          axis.sequence > 0 and axis.nativeAcknowledged and axis.desiredLateral and axis.lateralActive and
          axis.intentProducerSessionId == self.slc_producer_session and
          0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime <= native.observedMonoTime <= now_ns and
          now_ns - axis.sourceCarStateMonoTime <= AXIS_MAX_AGE_NS and
          not feedback.qualified and not feedback.retention_qualified and not feedback.paused and
          not feedback.awaiting and not feedback.retention_pending)
      except (AttributeError, KeyError, TypeError, ValueError):
        host_requested = False
    previously_acknowledged = bool(acknowledged is not None and acknowledged[0] == key and
                                    0 < acknowledged[1] <= native.observedMonoTime) if native is not None else False
    if not latched or not panda_ready or key is None:
      self._honda_aol_acknowledgment = None
    elif native.requestedLateral and native.lateralAllowed:
      self._honda_aol_acknowledgment = (key, int(native.observedMonoTime))
    elif acknowledged is not None and acknowledged[0] != key:
      self._honda_aol_acknowledgment = None
    return honda_native_observation(native, latched=latched, panda_ready=panda_ready, restricted=restricted,
      now_ns=now_ns, pending_since_ns=pending_since_ns,
      previously_acknowledged=previously_acknowledged, host_requested_lateral=host_requested)

  def aol_axis_session(self) -> str:
    # pandad stamps aolSafetyWire with selfdrived's aolAxisState session, not card's producer session.
    seen = getattr(self.sm, 'seen', {})
    if 'aolAxisState' in seen and seen['aolAxisState'] and self.sm['aolAxisState'].sessionId:
      return str(self.sm['aolAxisState'].sessionId)
    return self.slc_producer_session

  def observe_aol_calibration(self, CS, now_ns: int, standard_enabled: bool) -> None:
    calibration_events = None
    event_ns = int(self.sm.logMonoTime['onroadEvents'])
    if (self.sm.updated['onroadEvents'] and self.sm.valid['onroadEvents'] and
        0 < event_ns <= now_ns and now_ns - event_ns <= 1_500_000_000):
      calibration_events = self.sm['onroadEvents']
    intent = self.aol_card_intent
    if intent is not None:
      intent.observe_calibration(CS, events=calibration_events, standard_enabled=standard_enabled)

  def state_publish(self, CS: car.CarState, RD: structs.RadarDataT | None):
    """carState and carParams publish loop"""

    # Publish the finalized CP immediately, then retain the segment cadence.
    if not self.car_params_published or self.sm.frame % int(50. / DT_CTRL) == 0:
      cp_send = messaging.new_message('carParams')
      cp_send.valid = True
      cp_send.carParams = self.CP
      self.pm.send('carParams', cp_send)
      self.car_params_published = True

    co_send = messaging.new_message('carOutput')
    co_send.valid = self.sm.all_checks(['carControl'])
    co_send.carOutput.actuatorsOutput = self.last_actuators_output
    self.learning_feedback_publication = None
    capture = self._feedback_capture(int(co_send.logMonoTime))
    if capture is not None:
      try:
        # Replay needs valid, paired evidence.
        paired = capture.applied is None or capture.applied is self.learning_applied_evidence
        self.learning_feedback_publication = capture.publication(co_send, defer_hashes=bool(CS.canValid and paired))
      except Exception:
        capture.invalidate()  # Optional observation cannot affect the original CO.
    self.pm.send('carOutput', co_send)

    # Wake controlsd while applying the last command.
    cs_send = messaging.new_message('carState')
    if (self.slc_replay or self.curve_replay or getattr(self, 'conditional_replay', False)) and REPLAY and hasattr(self, 'can_log_mono_time'):
      cs_send.logMonoTime = int(self.can_log_mono_time)
    cs_send.valid = CS.canValid
    cs_send.carState = CS
    personality_tracker = getattr(self, 'distance_personality_tracker', None)
    gm_claim = getattr(self, 'gm_distance_claim_tracker', None)
    if ((personality_tracker is not None and personality_tracker.suppress_distance_release) or
        (gm_claim is not None and gm_claim.suppress_distance_release) or
        (getattr(self, 'wheel_publisher', None) is not None and self.wheel_publisher.suppress_distance_release)):
      # This is the serialized carState copy. Keep the original parsed state
      # and raw CAN intact for the controller and diagnostics.
      cs_send.carState.buttonEvents = [event for event in CS.buttonEvents if not
                                       (event.type == car.CarState.ButtonEvent.Type.gapAdjustCruise and not event.pressed)]
    cs_send.carState.canErrorCounter = self.can_rcv_cum_timeout_counter
    cs_send.carState.cumLagMs = -self.rk.remaining * 1000.
    car_state_ns = int(cs_send.logMonoTime)
    brand = self.CP.brand
    if self.aol_replay:
      self.aol_sequence += 1
      intent_msg = messaging.new_message('aolIntentWire', 0)
      intent_msg.logMonoTime = car_state_ns
      intent_msg.valid = bool(cs_send.valid and self.aol_qualified)
      allowed_latch = pause_lateral = pause_longitudinal = False
      lateral_armed = False
      if self.aol_card_intent is not None:
        allowed_latch, pause_lateral, pause_longitudinal = self.aol_card_intent.output(CS)
        lateral_armed = self.aol_card_intent.allowed_latch
        if brand == 'subaru' and CS.canValid and not lateral_armed:
          stopped_can = getattr(self.aol_card_intent, '_stopped_can', None)
          # Retain only the paused indication on fresh, valid carState. Never request an axis.
          lateral_armed = bool(stopped_can and stopped_can.recovered and stopped_can.saw_error)
        paddle_denial = getattr(getattr(self, 'aol_transport_feedback', None), 'subaru_paddle_denial', None)
        if paddle_denial and not paddle_denial[3]:
          allowed_latch = False
      intent_deadline_ns = car_state_ns + 200_000_000
      publication = (getattr(self.aol_card_intent, 'intent_publication', None) if brand == 'volkswagen' else None)
      if publication is not None:
        allowed_latch, pause_lateral, pause_longitudinal, lateral_armed, intent_deadline_ns = publication(CS, car_state_ns)
      intent_msg.aolIntentWire = encode_intent(IntentState(
        self.slc_producer_session, self.aol_sequence, car_state_ns, car_state_ns,
        intent_deadline_ns, allowed_latch, pause_lateral, pause_longitudinal, self.aol_qualified, lateral_armed,
        bool(getattr(self.aol_card_intent, "optional_set_release_policy", lambda: False)())))
      self.pm.send('aolIntentWire', intent_msg)

    # carState wakes selfdrived. Commit its companion intent first, so a
    # consumer scheduled at the wakeup cannot sample the preceding intent.
    if brand == 'tesla':
      from openpilot.starpilot.car.tesla.stock_events import publish_stock_status
      internal = getattr(self.CI.CS, 'preap', None)
      if internal is not None:
        self.slc_cruise_event_id += 1
        publish_stock_status(self.pm, self.CP, internal, session=self.slc_producer_session,
                             sequence=self.slc_cruise_event_id, car_state_stamp=car_state_ns,
                             valid=bool(cs_send.valid and not CS.canTimeout))
    companion = None
    if getattr(self, 'toyota_dashboard_gap', False) and (gap := observed_gap(self.CI, CS)):
      companion = messaging.new_message('starpilotCarState', valid=True, logMonoTime=car_state_ns)
      companion.starpilotCarState.sourceCarStateMonoTime = car_state_ns
      companion.starpilotCarState.toyotaDashGap = gap
    if brand == 'tesla' and self.CP.openpilotLongitudinalControl and qualified_tesla_preap(self.CP):
      from openpilot.starpilot.car.tesla.pedal_events import pedal_companion
      companion = pedal_companion(self.CI.CS.preap, getattr(self, 'RI', None), cs_send)
    elif brand == 'tesla':
      from openpilot.starpilot.car.tesla.pedal_events import stock_radar_companion
      companion = stock_radar_companion(self.CP, getattr(self, 'RI', None), cs_send)
    if getattr(self, 'prius_radar_stop', None) is not None:
      if companion is None:
        companion = messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=car_state_ns)
      companion.starpilotCarState.sourceCarStateMonoTime = car_state_ns
      companion.starpilotCarState.toyotaRadarBrakeHold = self.prius_radar_stop_active
    steering_authority = getattr(self.CI.CS, 'steering_authority', None)
    if brand == 'gm' and steering_authority is not None and steering_authority.enabled:
      companion = messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=car_state_ns)
      companion.starpilotCarState.lateralAuthorityUnavailable = bool(steering_authority.latched)
      companion.starpilotCarState.sourceCarStateMonoTime = car_state_ns
    if brand == 'gm' and getattr(self.CI.CS, 'gm_regen_gear', False) and CS.canValid and not CS.canTimeout:
      if companion is None:
        companion = messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=car_state_ns)
      companion.starpilotCarState.sourceCarStateMonoTime = car_state_ns
      companion.starpilotCarState.gmRegenGear = True
    if brand == 'tesla':
      info = getattr(self.CI.CC, 'steering_limit_info', None)
      if info:
        if companion is None:
          companion = messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=car_state_ns)
        companion.starpilotCarState.sourceCarStateMonoTime = car_state_ns
        companion.starpilotCarState.steeringLimitInfo = info
    if getattr(self, 'learning_applied_evidence', None) is not None:
      try:
        from openpilot.starpilot.flm.evidence_hooks import applied_message
        # Commit the optional child only after it is complete. A failed writer
        # must not publish partial trust or discard existing GM authority/GPS.
        learning_companion = (companion.as_reader().as_builder() if companion is not None else
          messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=car_state_ns))
        if applied_message(learning_companion, self.learning_applied_evidence) is not True:
          raise ValueError('optional applied evidence write failed')
        companion = learning_companion
      except Exception:
        self._clear_learning_evidence()
    publication = getattr(self, 'learning_feedback_publication', None)
    if publication is not None:
      try:
        feedback_companion = (companion.as_reader().as_builder() if companion is not None else
          messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=car_state_ns))
        self.learning_feedback_writer(feedback_companion.starpilotCarState, publication)
        companion = feedback_companion
      except Exception:
        self.learning_feedback_publication = None
    if brand == 'mazda':
      from openpilot.starpilot.car.mazda.dashboard import compose
      companion = compose(self.CP, self.CI.CS, CS, companion, car_state_stamp=car_state_ns)
    elif brand == 'hyundai':
      from openpilot.starpilot.car.hyundai.dashboard import compose as hyundai_compose
      companion = hyundai_compose(self.CP, self.CI.CS, CS, companion, car_state_stamp=car_state_ns)
    brake_lights = getattr(self.CI.CS, 'brake_lights', None)
    if type(brake_lights) is bool and CS.canValid and not CS.canTimeout:
      if companion is None:
        companion = messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=car_state_ns)
      companion.starpilotCarState.sourceCarStateMonoTime = car_state_ns
      companion.starpilotCarState.brakeLights = brake_lights
      if self.pending_lamp_update is not None:
        try:
          self.params.put(lamp_detection.KEY, self.pending_lamp_update, block=False)
        except (UnknownKeyName, OSError):
          cloudlog.warning("Could not save brake light detection")
        self.pending_lamp_update = None
    self.car_gps_publisher.update(self.CI.CS, self.pm, companion)
    self.pm.send('carState', cs_send)
    if getattr(self, 'learning_stamp_observer', None) is not None:
      self.learning_car_state_source_ns = car_state_ns

    wheel = getattr(self, 'wheel_publisher', None)
    if wheel is not None:
      if (getattr(self, 'slc_control_enabled', False) and self.CC_prev.enabled and self.sm['carControl'].enabled and
          any(action == 10 for _, action in self.wheel_commands)):
        self.slc_wheel_adopt = (car_state_ns, self.v_cruise_helper.v_cruise_kph)
      wheel.publish(self.wheel_commands, self.CP, self.pm, now_ns=car_state_ns,
                    drive_id=int(self.sm['deviceState'].startedMonoTime), source_car_ns=car_state_ns,
                    source_control_ns=int(self.sm.logMonoTime['carControl']))

    if self.slc_replay:
      source = messaging.new_message('slcDashboardObservation')
      source.logMonoTime = car_state_ns
      source.valid = bool(cs_send.valid)
      evidence = getattr(self.CI.CS, 'dashboard_limit', None)
      source.slcDashboardObservation.producerSessionId = self.slc_producer_session
      source.slcDashboardObservation.carStateLogMonoTime = car_state_ns
      if evidence is not None:
        observation = evidence.observation
        source.slcDashboardObservation.status = observation.status.value
        source.slcDashboardObservation.speedMps = observation.speed_mps
        source.slcDashboardObservation.observedMonoTime = observation.observed_ns
        source.slcDashboardObservation.validUntilMonoTime = observation.valid_until_ns
        source.slcDashboardObservation.episode = observation.episode
      self.pm.send('slcDashboardObservation', source)

    change = self.v_cruise_helper.slc_cruise_change
    if self.slc_replay or self.curve_replay:
      if change is not None:
        self.slc_receipts.append(('driverChange', change, change[0], change[1], car_state_ns))
      for kind, detail, previous_mps, selected_mps, observed_ns in self.slc_receipts:
        self.slc_cruise_event_id += 1
        event = messaging.new_message('slcCruiseEvent')
        event.logMonoTime = car_state_ns
        event.valid = bool(cs_send.valid)
        record = event.slcCruiseEvent
        record.eventId = self.slc_cruise_event_id
        record.producerSessionId = self.slc_producer_session
        record.observedMonoTime = observed_ns
        record.kind = kind
        record.previousMps = previous_mps
        record.selectedMps = selected_mps
        if kind == 'driverChange':
          assert isinstance(detail, tuple) and len(detail) == 4
          record.button, record.longPress = detail[2], detail[3]
          if self.v_cruise_helper.slc_wheel_tap is not None:
            record.sessionId, record.wheelOverrideSince = self.v_cruise_helper.slc_wheel_tap
        elif kind in ('confirmationAccept', 'confirmationReject'):
          record.button = detail.button
          record.sessionId = detail.pending.session_id
          record.decisionId = detail.pending.decision_id
          record.presentationId = detail.pending.presentation_id
        elif kind == 'curveAccelPress':
          record.button = 'accel'
        elif kind == 'engagementAdopt':
          record.sessionId = str(detail.sessionId)
          record.decisionId = int(detail.decisionId)
          record.presentationId = int(detail.presentationId)
          record.button = 'decel'
        else:
          tesla_set_speed_card.write_receipt(record, kind, detail)
        self.pm.send('slcCruiseEvent', event)

    self.publish_traffic_receipt(cs_send)

    self.radar_publish(RD)

  def radar_update(self, can_list):
    RD = self.RI.update(can_list)
    decoder = getattr(self, "zerog_radar", None)
    if decoder is not None:
      if RD is not None and (RD.errors.canError or RD.errors.radarFault or RD.errors.wrongConfig or RD.errors.radarUnavailableTemporary):
        decoder.vehicle_fault()
        return RD
      return decoder.update(can_list, self.RI.v_ego, self.zerog_can_valid)
    return RD

  def radar_publish(self, RD):
    if RD is not None:
      tracks_msg = messaging.new_message('radarTracks')
      tracks_msg.valid = not RD.errors.canError
      tracks_msg.radarTracks = RD
      self.pm.send('radarTracks', tracks_msg)

  from openpilot.starpilot.traffic_receipt import publish_traffic_receipt as publish_traffic_receipt

  ioniq6_panda_diagnostic_ready = ioniq6_panda_diagnostic_ready

  def update_vehicle_state_context(self, state):
    update_startup_state_context(self, state, clock_pair_ns)

  def save_previous_car_params(self):
    prev_cp = get_cache(self.params, "CarParamsPersistent")
    if prev_cp is not None:
      with car.CarParams.from_bytes(prev_cp) as previous:
        put_cache(self.params, "CarParamsPrevRoute", previous, block=True)

  stage_ioniq6_startup_readiness = stage_ioniq6_startup_readiness

  startup_diagnostic_admission = startup_diagnostic_admission

  startup_panda_configured = startup_panda_configured

  def _prepare_feedback_capture(self):
    from openpilot.starpilot.flm.feedback_observation import card_capture_for
    from openpilot.starpilot.flm.feedback_wire import write_publication
    from openpilot.starpilot.flm.runtime_adapter_registry import car_params_digest

    # The first calibrated receipt can arrive after lateral is active.
    import_module('openpilot.starpilot.flm.learning_wire')
    import_module('openpilot.starpilot.flm.physical_input_observation')
    self._feedback_cp_sha256 = car_params_digest(self.CP)
    self.learning_feedback_writer = write_publication
    self.learning_feedback_factory = card_capture_for

  def _feedback_capture(self, now_ns):
    try:
      factory = self.learning_feedback_factory
      if factory is None:
        self.learning_feedback_capture = None
        return None
      return factory(self, now_ns)
    except Exception:
      self.learning_feedback_capture = None
      return None

  def _invalidate_feedback_output(self, *, assignment=False):
    capture = getattr(self, 'learning_feedback_capture', None)
    if capture is not None:
      try:
        if assignment:
          capture.begin_assignment()
        else:
          capture.invalidate()
      except Exception:
        self.learning_feedback_capture = None

  def _clear_learning_evidence(self):
    self._invalidate_feedback_output()
    self.learning_feedback_publication = None
    self.learning_stamp_observer = None
    self.learning_applied_evidence = self.learning_previous_applied_evidence = None
    self.learning_send_mono_ns = self.learning_send_committed_mono_ns = 0
    self.learning_car_state_source_ns = 0

  def record_learning_send_stamp(self, observed_ns):
    # Metadata only; no permission, coordinate conversion, or extra clock sample.
    self.learning_send_mono_ns = int(observed_ns)

  def _observe_learning_send_stamp(self, observed_ns):
    try:
      observer = getattr(self, 'learning_stamp_observer', None)
      if observer is not None:
        observer(observed_ns)
    except Exception:
      self._clear_learning_evidence()

  def publish_sendcan(self, frames, valid=True):
    if valid:
      frames = order_controller_can(getattr(self, 'CI', None), frames)
    steering_authority = getattr(getattr(getattr(self, 'CI', None), 'CS', None), 'steering_authority', None)
    monitored_steering = (getattr(getattr(self, 'CP', None), 'brand', None) == 'gm' and
                          steering_authority is not None and steering_authority.enabled)
    observer=getattr(self,'learning_stamp_observer',None)
    self.learning_send_mono_ns=self.learning_send_committed_mono_ns=0
    if observer is None:
      packet = can_list_to_can_capnp(frames, msgtype='sendcan', valid=valid)
    else:
      packet = can_list_to_can_capnp(frames, msgtype='sendcan', valid=valid,source_observer=self._observe_learning_send_stamp)
    if getattr(self, 'volt_cc_selected', False):
      # CAN producer/parser and pandad send age use BOOTTIME; Python controls/device envelopes use MONOTONIC.
      builder = messaging.log_from_bytes(packet).as_builder()
      builder.logMonoTime = int(getattr(self, 'volt_cc_now_boot_ns', 0))
      packet = builder.to_bytes()
    elif self.volt_startup_keepalive() or monitored_steering or (self.gm_startup_keepalive() and not self.initialized_prev):
      builder = messaging.log_from_bytes(packet).as_builder()
      builder.logMonoTime = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
      packet = builder.to_bytes()
    if self.vehicle_startup.owner is not None:
      with self.vehicle_startup.send_lock:
        self.pm.send('sendcan', packet)
      # Successful send acknowledgment is outside the sender lock, before any join.
      self.vehicle_startup.sent(frames, valid=valid)
    elif self.ioniq6_long_prearmed and self.ioniq6_keepalive is not None:
      # The diagnostic sender and the normal controller share one PubSocket.
      with self.ioniq6_keepalive.lock:
        self.pm.send('sendcan', packet)
    else:
      self.pm.send('sendcan', packet)
    self.learning_send_committed_mono_ns=self.learning_send_mono_ns

  def volt_cc_control_current(self):
    pair = clock_pair_ns()
    if pair is None or REPLAY:
      self.volt_cc_boot_offset_ns = None
      return False
    now_ns, boot_ns = pair
    offset = boot_ns - now_ns
    if self.volt_cc_boot_offset_ns is None or abs(offset - self.volt_cc_boot_offset_ns) > CLOCK_PAIR_MAX_SKEW_NS:
      self.volt_cc_boot_offset_ns = offset
      self.volt_cc_source_floor_ns = now_ns
      return False
    sm = self.sm
    if not all(sm.seen[name] and sm.alive[name] and sm.valid[name] for name in ('carControl', 'deviceState')):
      return False
    drive_id = int(sm['deviceState'].startedMonoTime)
    if not sm['deviceState'].started or drive_id <= 0:
      return False
    for name, limit in (('carControl', 150_000_000), ('deviceState', 2_000_000_000)):
      source_ns, receipt_ns = int(sm.logMonoTime[name]), int(sm.recv_time[name] * 1e9)
      if (not max(drive_id, self.volt_cc_source_floor_ns) < source_ns <= receipt_ns <= now_ns or
          now_ns - source_ns > limit or now_ns - receipt_ns > limit):
        return False
    self.volt_cc_drive_id = drive_id
    self.volt_cc_now_boot_ns = boot_ns
    self.gm_cc_now_mono_ns = now_ns
    return True

  def gm_cc_plan_adjustment(self, after_ns: int, CS, curve_ceiling) -> bool:
    sm = self.sm
    name = 'longitudinalPlan'
    if not sm.seen.get(name, False) or not sm.alive[name] or not sm.valid[name]:
      return False
    source_ns, receipt_ns = int(sm.logMonoTime[name]), int(sm.recv_time[name] * 1e9)
    now_ns = self.gm_cc_now_mono_ns
    if not after_ns < source_ns <= sm.logMonoTime['carControl'] or not source_ns <= receipt_ns <= now_ns:
      return False
    if now_ns - source_ns > 150_000_000:
      return False
    plan = sm[name]
    source = str(plan.longitudinalPlanSource)
    if source == 'e2e' and not (plan.hasLead or plan.shouldStop or plan.fcw) and plan.allowThrottle and curve_ceiling is None:
      # Ignore sub-1 km/h corrections over 2.5 s during setpoint rounding
      # and catch-up after a MAX increase. Keep larger overspeed corrections.
      gap_kph = CS.vCruise - CS.vEgo * CV.MS_TO_KPH
      if (0. < CS.vCruise < 255. and -.5 * CV.MPH_TO_KPH <= gap_kph <= 4. * CV.MPH_TO_KPH and
          plan.aTarget > -CV.KPH_TO_MS / 2.5):
        return False
    return bool(plan.shouldStop or source in ('lead0', 'lead1', 'lead2', 'e2e'))

  def gm_cc_curve_ceiling(self, after_ns: int):
    sm = self.sm
    name = 'slcState'
    if not sm.seen.get(name, False) or not sm.alive[name] or not sm.valid[name]:
      return None
    now_ns = self.gm_cc_now_mono_ns
    if not after_ns < sm.logMonoTime[name] <= now_ns:
      return None
    state = sm[name]
    curve = curve_observation(state, now_ns)
    if curve is not None and curve.applied and curve.controlling and after_ns < state.curve.modelMonoTime:
      return curve.ceiling_mps
    return None

  def controls_update(self, CS: car.CarState, CC: car.CarControl, *, initialize_only=False):
    """control update loop, driven by carControl"""

    if initialize_only:
      ioniq6_startup = self.ioniq6_startup_keepalive()
      ev6_startup = self.ev6_startup_keepalive()
      classic_startup = self.classic_startup_keepalive() or self.torque_ev_startup_keepalive()
      mixed_startup = self.mixed_startup_keepalive()
      now_ns = time.monotonic_ns()
      source_ns = int(self.sm.logMonoTime['carControl'])
      receipt_ns = int(self.sm.recv_time['carControl'] * 1e9)
      # A verified I6 ECU handoff needs inactive replacement traffic before the
      # first control message. A seen-but-stale producer still fails closed.
      first_neutral = ioniq6_startup and not self.sm.seen['carControl']
      if first_neutral:
        if (not CS.canValid or CS.canTimeout or not self.ioniq6_host_warmed or
            CC.enabled or CC.latActive or CC.longActive or CC.actuators.torque != 0.0 or CC.actuators.accel != 0.0):
          return
        if not self.ci_initialized:
          if not self.ioniq6_panda_diagnostic_ready():
            return
          self.params.put_bool('ControlsReady', True)
          self.ci_initialized = True
      # Disabled torque/accel are commands; inactive curvature is only telemetry.
      if not first_neutral and (not (ioniq6_startup or mixed_startup or ev6_startup or classic_startup or self.gm_startup_keepalive() or
               (self.aol_replay and native_bootstrap_supported(self.CP) and self.vehicle_startup.owner is None)) or
          not CS.canValid or CS.canTimeout or
          not (self.sm.seen['carControl'] and self.sm.valid['carControl'] and self.sm.alive['carControl']) or
          not (0 < source_ns <= now_ns and now_ns - source_ns <= 150_000_000 and
               0 < receipt_ns <= now_ns and now_ns - receipt_ns <= 150_000_000) or
          CC.enabled or CC.latActive or CC.longActive or CC.actuators.torque != 0.0 or CC.actuators.accel != 0.0):
        return
      startup_owner = self.vehicle_startup.owner
      if (ev6_startup or classic_startup) and (startup_owner is None or not startup_owner.prepared_for(self.CP)):
        return

    if getattr(self, 'volt_cc_selected', False):
      if not self.volt_cc_control_current():
        self.publish_sendcan([], valid=False)
        return
      physical = getattr(self.CI.CS, 'volt_cc_physical', None)
      if physical is None or any(source - self.volt_cc_boot_offset_ns <= max(self.volt_cc_drive_id, self.volt_cc_source_floor_ns)
                                 for source in (physical.observed_ns, *physical.source_ns)):
        self.publish_sendcan([], valid=False)
        return
      if physical.button_credit_ns - self.volt_cc_boot_offset_ns <= max(self.volt_cc_drive_id, self.volt_cc_source_floor_ns):
        self.CI.CC.volt_cc_consumed_source_ns = physical.button_credit_ns

    if getattr(self.CI.CC, 'gm_cc_buttons', False):
      controller = self.CI.CC
      controller.gm_cc_metric = self.is_metric
      if self.volt_cc_selected:
        after_ns = max(self.volt_cc_drive_id, self.volt_cc_source_floor_ns)
      else:
        self.gm_cc_now_mono_ns = time.monotonic_ns()
        after_ns = self.volt_cc_source_floor_ns
      ceiling = (slc_physical.active_ceiling(
        self.sm, self.gm_cc_now_mono_ns,
        after_ns=max(after_ns, getattr(self, 'slc_source_floor_ns', 0)))
        if getattr(self, 'slc_control_enabled', False) else None)
      curve = self.gm_cc_curve_ceiling(after_ns)
      controller.gm_cc_adjustment_active = self.gm_cc_plan_adjustment(after_ns, CS, curve)
      controller.gm_cc_speed_ceiling_mps = curve if ceiling is None else ceiling if curve is None else min(ceiling, curve)

    from opendbc.car.hyundai.generic_hda2_startup import GenericHDA2Startup
    from opendbc.car.hyundai.ecu_startup import Outcome
    from opendbc.car.hyundai.radar_hda1_startup import RadarHDA1Startup
    startup_owner = self.vehicle_startup.owner
    deferred_hda = isinstance(startup_owner, (GenericHDA2Startup, RadarHDA1Startup))
    if deferred_hda and startup_owner.outcome is Outcome.STOCK_RESTART_PENDING:
      self.publish_sendcan([], valid=False)
      return
    if initialize_only and ((deferred_hda and startup_owner.outcome is Outcome.PENDING) or
                            (self.mixed_startup_keepalive() and (startup_owner is None or startup_owner.pending_target))):
      # Fresh disabled controls alone are insufficient: finish the host's
      # selfdriveInitializing phase before suppressing factory ADAS output.
      return

    if not self.ci_initialized:
      # Keep stock ECU output intact until CAN and controls are ready.
      if (not CS.canValid or CS.canTimeout or not self.sm.valid['carControl'] or
          not self.sm.all_alive(['carControl'])):
        self.publish_sendcan([], valid=False)
        return
      mixed = self.vehicle_startup.owner if self.mixed_startup_keepalive() else None
      from opendbc.car.hyundai.g90_startup import G90Startup
      from opendbc.car.hyundai.torque_ev_startup import TorqueEVStartup
      from opendbc.car.hyundai.ev6_startup import EV6Startup
      from opendbc.car.hyundai.ecu_startup import Outcome
      classic = self.vehicle_startup.owner
      if isinstance(classic, (G90Startup, TorqueEVStartup, EV6Startup, GenericHDA2Startup, RadarHDA1Startup)) and classic.outcome is Outcome.PENDING:
        now = time.monotonic_ns()
        source = int(self.sm.logMonoTime['carControl'])
        receipt = int(self.sm.recv_time['carControl'] * 1e9)
        current = bool(self.sm.seen['carControl'] and self.sm.alive['carControl'] and self.sm.valid['carControl'] and
                       0 < source <= now and now - source <= 150_000_000 and
                       0 < receipt <= now and now - receipt <= 150_000_000)
        inactive = not (CC.enabled or CC.latActive or CC.longActive or CC.actuators.torque != 0.0 or CC.actuators.accel != 0.0)
        sources = classic.sources_current(self.CI, time.clock_gettime_ns(time.CLOCK_BOOTTIME))
        if not current or not inactive or not sources or CS.accFaulted or CS.cruiseState.enabled or not self.startup_diagnostic_admission():
          self.publish_sendcan([], valid=False)
          return
        # The driver may have shifted out of Park during initialization. Leave factory ADAS untouched.
        if (isinstance(classic, GenericHDA2Startup) and (classic.sorento or self.CP.carFingerprint == HYUNDAI_CAR.KIA_CARNIVAL_2025) and
            (not CS.standstill or CS.gearShifter != car.CarState.GearShifter.park)):
          self.publish_sendcan([], valid=False)
          return
        request_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        classic.commit_pending(self.CI, sources_current=sources, control_current=current)
        if classic.outcome is Outcome.PENDING:
          self.publish_sendcan([], valid=False)
          return
        if classic.outcome is Outcome.STOCK_RESTART_PENDING:
          if self.CP.carFingerprint == HYUNDAI_CAR.KIA_CARNIVAL_2025:
            from openpilot.starpilot.car.hyundai import carnival_request_snapshot
            self.carnival_request = carnival_request_snapshot(CS, getattr(self, "_deferred_radar_can", None), request_ns)
          cloudlog.error("HDA takeover unconfirmed, waiting for factory cruise in Park")
          self.publish_sendcan([], valid=False)
          return
      elif mixed is not None and mixed.pending_target:
        now = time.monotonic_ns()
        current = (self.sm.seen['carControl'] and self.sm.alive['carControl'] and self.sm.valid['carControl'] and
                   0 < int(self.sm.logMonoTime['carControl']) <= now and now - int(self.sm.logMonoTime['carControl']) <= 150_000_000 and
                   0 < int(self.sm.recv_time['carControl'] * 1e9) <= now and now - int(self.sm.recv_time['carControl'] * 1e9) <= 150_000_000)
        inactive = not (CC.enabled or CC.latActive or CC.longActive or CC.actuators.torque != 0.0 or CC.actuators.accel != 0.0)
        sources = mixed.sources_current(self.CI, time.clock_gettime_ns(time.CLOCK_BOOTTIME))
        if not current or not inactive or not sources:
          self.publish_sendcan([], valid=False)
          return
        mixed.commit_pending(self.CI, sources_current=sources, control_current=current)
      elif self.ioniq6_long_prearmed:
        if self.ioniq6_long_lost or not self.ioniq6_panda_diagnostic_ready():
          self.publish_sendcan([], valid=False)
          return
      elif getattr(self, 'ioniq6_long_pending', False):
        # Panda is still in its diagnostic safety mode here. Take over only
        # after the control producer is ready, then request Hyundai safety.
        if not self.ioniq6_panda_diagnostic_ready():
          self.publish_sendcan([], valid=False)
          return
        handoff_started = time.monotonic()
        if handoff_started - self.ioniq6_last_preflight_at < 0.5:
          self.publish_sendcan([], valid=False)
          return
        self.ioniq6_last_preflight_at = handoff_started
        try:
          self.ioniq6_handoff_result = confirm_ioniq6_prepared_takeover(*self.can_callbacks, ecan_bus=self.CI.CC.CAN.ECAN)
        except Exception:
          cloudlog.exception("Ioniq 6 takeover transaction failed")
          self.ioniq6_handoff_result = None
        result = self.ioniq6_handoff_result
        cloudlog.event('ioniq6_long_handoff',
                       outcome=result.outcome.name if result is not None else 'EXCEPTION',
                       reason=result.reason if result is not None else 'transaction_exception',
                       elapsed_s=round(time.monotonic() - handoff_started, 3))
        if result is not None and result.outcome is HandoffOutcome.NOT_READY:
          self.publish_sendcan([], valid=False)
          return
        self.ioniq6_long_pending = False
        if result is None or result.outcome is not HandoffOutcome.CONFIRMED:
          self.ioniq6_long_lost = True
          self.ci_initialized = True
          CS.canValid = False
          self.publish_sendcan([], valid=False)
          return
        self.ioniq6_long_prearmed = True
        # The transaction consumed Card's CAN cursor. Rewarm the host parser
        # from post-handoff independent inputs before its first controller TX.
        self.ioniq6_host_warmed = False
        self.ioniq6_handoff_source_floor_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        self.ioniq6_restore_callbacks = self.can_callbacks
      elif self.vehicle_startup.owner is None:
        self.CI.init(self.CP, *self.can_callbacks)
      self.params.put_bool("ControlsReady", True)
      self.ci_initialized = True

    if initialize_only:
      if ioniq6_startup:
        if (not self.ioniq6_host_warmed or self.ioniq6_long_lost or
            not self.startup_panda_configured() or any(ps.faults for ps in self.sm['pandaStates'])):
          return
        self.ioniq6_panda_armed = True
        if self.ioniq6_keepalive is not None:
          self.ioniq6_keepalive.stop()
        if self.ioniq6_long_lost:
          return
        inactive = car.CarControl.new_message().as_reader()
        self._invalidate_feedback_output(assignment=True)
        self.last_actuators_output, can_sends = self.CI.apply(inactive, time.clock_gettime_ns(time.CLOCK_BOOTTIME))
        self.publish_sendcan(can_sends, valid=CS.canValid)
        return
      if (ev6_startup or classic_startup) and any(ps.faults for ps in self.sm['pandaStates']):
        return
      if mixed_startup:
        owner = self.vehicle_startup.owner
        if owner is None:
          return
        now_boot_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        if (not owner.pending_target and self.startup_panda_configured() and
            owner.sources_current(self.CI, now_boot_ns)):
          inactive = car.CarControl.new_message().as_reader()
          self._invalidate_feedback_output(assignment=True)
          self.last_actuators_output, can_sends = self.CI.apply(inactive, now_boot_ns)
          self.publish_sendcan(can_sends, valid=CS.canValid)
        return
      if (((isinstance(self.CI, GMInterface) and self.gm_startup_keepalive()) or ev6_startup or classic_startup) and
          self.startup_panda_configured(inactive_keepalive=True)):
        inactive = car.CarControl.new_message().as_reader()
        now_boot_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        if ev6_startup or classic_startup:
          now_mono_ns = time.monotonic_ns()
          source_ns = int(self.sm.logMonoTime['carControl'])
          receipt_ns = int(self.sm.recv_time['carControl'] * 1e9)
          current = bool(0 < source_ns <= now_mono_ns and now_mono_ns - source_ns <= 150_000_000 and
                         0 < receipt_ns <= now_mono_ns and now_mono_ns - receipt_ns <= 150_000_000)
          if not self.vehicle_startup.before_control(configured=True, ci=self.CI, now_ns=now_boot_ns, control_current=current):
            self.publish_sendcan([], valid=False)
            return
          self._invalidate_feedback_output(assignment=True)
          self.last_actuators_output, can_sends = self.CI.apply(inactive, now_boot_ns)
        else:
          self._invalidate_feedback_output(assignment=True)
          self.last_actuators_output, can_sends = cast(GMInterface, self.CI).apply(inactive, now_boot_ns, startup_keepalive=True)
        self.publish_sendcan(can_sends, valid=CS.canValid)
      return

    self.vehicle_startup.check()
    now_ns = time.monotonic_ns()
    control_fresh = bool(self.sm.seen['carControl'] and self.sm.alive['carControl'] and
                           0 < int(self.sm.logMonoTime['carControl']) <= now_ns and
                           now_ns - int(self.sm.logMonoTime['carControl']) <= 150_000_000 and
                           0 < int(self.sm.recv_time['carControl'] * 1e9) <= now_ns and
                           now_ns - int(self.sm.recv_time['carControl'] * 1e9) <= 150_000_000)
    control_current = control_fresh and self.sm.valid['carControl']
    if self.vehicle_startup.owner is not None and not self.vehicle_startup.before_control(
        configured=self.startup_panda_configured(), ci=self.CI,
        now_ns=time.clock_gettime_ns(time.CLOCK_BOOTTIME), control_current=control_current):
      from opendbc.car.hyundai.g90_startup import G90Startup
      from openpilot.selfdrive.car.startup_panda import panda_identity_current
      frames = []
      if isinstance(startup_owner, G90Startup) and control_fresh and panda_identity_current(self):
        frames = startup_owner.cluster_loss_frames(self.CI, time.clock_gettime_ns(time.CLOCK_BOOTTIME), self.sm['pandaStates'][0])
      self.publish_sendcan(frames, valid=False)
      return

    if getattr(self, 'ioniq6_long_selected', False) and not self.ioniq6_long_prearmed:
      CS.canValid = False
      self.publish_sendcan([], valid=False)
      return

    if self.ioniq6_long_prearmed:
      panda_matches = self.ioniq6_panda_matches()
      if not panda_matches and self.ioniq6_panda_armed:
        self.ioniq6_long_lost = True
      self.ioniq6_panda_armed |= panda_matches
      if not panda_matches or not self.ioniq6_host_warmed or self.ioniq6_long_lost or not CS.canValid:
        self.publish_sendcan([], valid=False)
        return

    if self.sm.valid['carControl'] and self.sm.all_alive(['carControl']):
      if self.mixed_startup_keepalive() and (startup_owner is None or not startup_owner.handed_off):
        # The first admitted replacement cycle is always neutral; the actual
        # send receipt, not reaching apply(), transfers diagnostic continuity.
        CC = car.CarControl.new_message().as_reader()
      if self.ioniq6_long_prearmed and self.ioniq6_keepalive is not None:
        self.ioniq6_keepalive.stop()
        if self.ioniq6_long_lost:
          self.publish_sendcan([], valid=False)
          return
      steering_authority = getattr(self.CI.CS, 'steering_authority', None)
      monitored_steering = self.CP.brand == 'gm' and steering_authority is not None and steering_authority.enabled
      now_nanos = (self.volt_cc_now_boot_ns if getattr(self, 'volt_cc_selected', False) else
                   self.can_log_mono_time if REPLAY else
                   time.clock_gettime_ns(time.CLOCK_BOOTTIME) if self.volt_startup_keepalive() or monitored_steering else
                   int(time.monotonic() * 1e9))
      if getattr(self.CI.CC, "speed_sync", None) is not None:
        from openpilot.starpilot.car.tesla_speed_sync_context import publish_context
        publish_context(self, CS)
      learning_snapshot = None
      if getattr(self, 'learning_stamp_observer', None) is not None:
        try:
          from openpilot.starpilot.flm.evidence_hooks import begin_applied_frame, applied_snapshot
          begin_applied_frame(self)
          learning_snapshot = applied_snapshot
        except Exception:
          self._clear_learning_evidence()
      self._invalidate_feedback_output(assignment=True)
      if self.CP.brand == "subaru":
        from openpilot.starpilot.car.subaru.software_cruise_caller import update as update_subaru_software_cruise
        update_subaru_software_cruise(self, CS, CC, now_nanos)
        from openpilot.starpilot.car.subaru.sng_caller import update as update_subaru_sng
        update_subaru_sng(self, CS, CC, now_nanos)
        from openpilot.starpilot.car.subaru.stop_start_caller import update as update_subaru_startup
        update_subaru_startup(self, now_nanos)
        subaru_aol.sync_legacy_card_lateral(self, CS, CC)
      if getattr(self, "redneck_cruise", None):
        self.redneck_cruise.update(self, CS, CC, now_nanos)
      paddle_denial = getattr(getattr(self, 'aol_transport_feedback', None), 'subaru_paddle_denial', None)
      if CC.latActive and not CC.enabled and paddle_denial and not paddle_denial[3]:
        suppressed = CC.as_builder()
        suppressed.latActive = False
        CC = suppressed.as_reader()
      if (radar_hold := getattr(self, 'prius_radar_stop', None)) is not None:
        self.CI.CC.prius_radar_stop_active = self.prius_radar_stop_active
        if radar_hold.latched:
          limited = CC.as_builder()
          limited.cruiseControl.resume = False
          if not self.prius_radar_stop_active:
            limited.longActive = False
            limited.cruiseControl.cancel = CS.cruiseState.enabled
          CC = limited.as_reader()
      if (getattr(self, 'vw_lead_radar', None) is not None and
          self.CI.CC.frame % self.CI.CC.CCP.ACC_HUD_STEP == 0):
        self.CI.CC.hud_lead_distance_m = self._vw_lead_distance(CC, now_nanos)
      if getattr(self, 'volvo_plan', None) is not None:
        self.CI.CC.c1_plan = self.volvo_plan.update(time.monotonic_ns(), CS.vEgo, CC.actuators.accel)
      if self.CP.brand == 'volkswagen' and self.CP.openpilotLongitudinalControl and CS.gasPressed and CC.cruiseControl.override:
        from opendbc.car.volkswagen.carcontroller import CarController as VolkswagenController
        if isinstance(self.CI.CC, VolkswagenController) and self.mqb_driver_override(CS, CC, now_nanos):
          self.CI.CC.mqb_gas_override_ns = now_nanos
      self.last_actuators_output, can_sends = self.CI.apply(CC, now_nanos)
      stock_slc = getattr(self, 'stock_slc', None)
      if stock_slc is not None:
        frame = stock_slc.update(self, CS, CC, now_nanos)
        if frame is not None:
          can_sends.append(frame)
      if (cluster := getattr(self, "civic_cluster", None)) is not None:
        can_sends.extend(cluster.update(CS, CC, self.can_log_mono_time if REPLAY else time.clock_gettime_ns(time.CLOCK_BOOTTIME)))
      self.publish_sendcan(can_sends, valid=CS.canValid)
      if learning_snapshot is not None and self.learning_send_committed_mono_ns:
        try:
          self.learning_applied_evidence = learning_snapshot(self, CC, CS, self.last_actuators_output,
            apply_ns=self.learning_send_committed_mono_ns, state_ns=self.learning_car_state_source_ns)
          capture = getattr(self, 'learning_feedback_capture', None)
          if capture is not None:
            try:
              capture.committed(self.last_actuators_output, self.learning_applied_evidence)
            except Exception:
              self.learning_feedback_capture = None  # Keep the original applied evidence.
        except Exception:
          self._clear_learning_evidence()

      self.CC_prev = CC

  def step(self):
    if self.CP.brand == 'ford' and self.aol_card_intent is not None:
      with ford_qualification_cycle(self.CP):
        return self._step()
    return self._step()

  def mqb_driver_override(self, CS, CC, now):
    from opendbc.car import Bus
    from opendbc.car.volkswagen.carstate import CarState as VolkswagenState
    from opendbc.car.volkswagen.long_aol import qualified

    sm = self.sm
    if not isinstance(self.CI.CS, VolkswagenState) or not qualified(self.CP):
      return False
    if (not self.ci_initialized or not CC.enabled or CC.longActive or not CC.cruiseControl.override or
        CC.cruiseControl.resume or not CS.gasPressed or CS.brakePressed or CS.parkingBrake or CS.standstill or
        not (CS.vEgoRaw > max(0.25, self.CP.minEnableSpeed)) or self.CI.CS.esp_hold_confirmation or CS.stockAeb or CS.stockFcw or
        CS.gearShifter not in (car.CarState.GearShifter.drive, *self.CI.DRIVABLE_GEARS) or CS.doorOpen or CS.seatbeltUnlatched or
        not CS.canValid or CS.canTimeout or CS.accFaulted or not CS.cruiseState.available or CS.cruiseState.nonAdaptive or
        CS.buttonEvents or not sm.all_checks(['carControl', 'pandaStates']) or
        not 0 < sm.logMonoTime['carControl'] <= now <= sm.logMonoTime['carControl'] + AXIS_MAX_AGE_NS):
      return False

    # controlsd requests PCM cancel whenever the engine reports active on non-PCM
    # cruise. Always respect the physical Cancel, MAIN and driver disengagement.
    buttons = self.CI.CS.gra_stock_values
    if (not buttons["GRA_Hauptschalter"] or buttons["GRA_Abbrechen"] or
        (CC.cruiseControl.cancel and not CS.cruiseState.enabled)):
      return False
    # selfdrived publishes events on change and once per second.
    events = sm['onroadEvents']
    event_ns = sm.logMonoTime['onroadEvents']
    if (not sm.seen['onroadEvents'] or not sm.valid['onroadEvents'] or not sm.alive['onroadEvents'] or
        not 0 < event_ns <= now <= event_ns + 1_500_000_000 or any(e.userDisable or e.softDisable or e.immediateDisable for e in events) or
        [e.name for e in events if e.overrideLongitudinal] != [EventName.gasPressedOverride]):
      return False
    cam = self.CI.can_parsers[Bus.cam]
    stamp = cam.ts_nanos["ACC_06"]["ACC_Status_ACC"]
    if (not 0 < stamp <= now < stamp + 40_000_000 or cam.vl["ACC_06"]["ACC_Status_ACC"] not in (3, 4) or
        not self.startup_panda_configured() or not sm['pandaStates'][-1].controlsAllowed or any(p.faults for p in sm['pandaStates'])):
      return False
    if not qualified(self.CP, marked_only=True):
      return True
    axis = current_axis(sm, now_ns=now)
    if (axis is None or not axis.nativeAcknowledged or not axis.desiredLongitudinal or not axis.longitudinalActive or
        axis.faultEventMonoTime != event_ns or not 0 < axis.sourceCarStateMonoTime <= axis.observedMonoTime or
        now - axis.sourceCarStateMonoTime > AXIS_MAX_AGE_NS):
      return False
    native = current_native(sm, self.CP, now_ns=now, axis_session_id=axis.sessionId)
    return bool(native is not None and native.requestedLongitudinal and native.longitudinalAllowed)

  def refresh_mqb_engagement(self, CS):
    # A native grant can arrive between the last standby command and the next
    # 50 Hz ACC slot. Pick up a queued controlsd command without waiting a cycle.
    from opendbc.car.volkswagen.long_aol import qualified
    from opendbc.car.volkswagen.values import CarControllerParams
    sm = self.sm
    cc = sm['carControl']
    if (not self.ci_initialized or not cc.enabled or cc.longActive or cc.cruiseControl.cancel or
        not CS.canValid or CS.canTimeout or CS.accFaulted or CS.gasPressed or CS.brakePressed or CS.parkingBrake or
        not CS.cruiseState.available or CS.cruiseState.enabled or CS.buttonEvents or
        not qualified(self.CP, marked_only=True) or self.CI.CC.frame % CarControllerParams.ACC_CONTROL_STEP or
        not sm.all_checks(['carControl'])):
      return

    now = time.monotonic_ns()
    axis = current_axis(sm, now_ns=now)
    if (axis is None or not axis.nativeAcknowledged or not axis.desiredLongitudinal or not axis.longitudinalActive or
        not 0 < sm.logMonoTime['carControl'] < axis.observedMonoTime or now - sm.logMonoTime['carControl'] > AXIS_MAX_AGE_NS):
      return
    native = current_native(sm, self.CP, now_ns=now, axis_session_id=axis.sessionId)
    if native is None or not native.requestedLongitudinal or not native.longitudinalAllowed:
      return
    msg = messaging.recv_one_or_none(sm.sock['carControl'])
    if msg is not None:
      received = time.monotonic_ns()
      sm.update_msgs(received * 1e-9, [msg], same_frame=True)
      # Never extend an expired grant or use a command from before the acknowledgment.
      control = sm['carControl']
      if (control.longActive and
          (not control.enabled or control.cruiseControl.cancel or control.cruiseControl.override or
           not axis.observedMonoTime <= msg.logMonoTime <= received <= min(axis.validUntilMonoTime, native.validUntilMonoTime))):
        sm.valid['carControl'] = False

  def _step(self):
    radar_hold = getattr(self, 'prius_radar_stop', None)
    CS, RD = self.state_update(defer_radar=radar_hold is None)
    if radar_hold is not None:
      now_ns = int(getattr(self, 'can_log_mono_time', 0)) if REPLAY else time.monotonic_ns()
      control_ns = self.sm.logMonoTime['carControl']
      self.prius_radar_stop_active = radar_hold.observe(
        cs=CS, cc=self.sm['carControl'], radar=self.RI.rcp, tracks=RD, now_ns=now_ns,
        control_current=self.sm.valid['carControl'] and 0 < control_ns <= now_ns and now_ns - control_ns <= 50_000_000)


    if self.vehicle_startup.owner is not None:
      self.vehicle_startup.maintain(configured=self.startup_panda_configured())
      owner = self.vehicle_startup.owner
      if getattr(owner, 'carnival_can', None) is not None:
        owner.observe_carnival_can(self._deferred_radar_can, time.clock_gettime_ns(time.CLOCK_BOOTTIME), CS)
      if not self.ci_initialized and getattr(owner, 'stock_monitor', None) is not None:
        if (owner.stock_restart_ready(self._deferred_radar_can, time.clock_gettime_ns(time.CLOCK_BOOTTIME)) and
            self.startup_diagnostic_admission()):
          # Restart all consumers together. Never rewrite the published CP in place.
          from openpilot.starpilot.car.hyundai import carnival_stock_hold
          try:
            carnival_stock_hold().touch(mode=0o600)
          except OSError:
            cloudlog.exception("Cannot hold HDA on stock cruise for this ignition")
            owner.stock_monitor = None
          else:
            if getattr(owner, "carnival_failure", None):
              snapshot = json.loads(getattr(self, "carnival_request", None) or "{}")
              self.carnival_request = json.dumps({**snapshot, **owner.carnival_failure})
            if getattr(self, "carnival_request", None):
              try:
                with carnival_stock_hold().open("r+") as hold:
                  hold.write(self.carnival_request)
                  hold.truncate()
              except OSError:
                cloudlog.exception("Cannot record Carnival refusal context")
            self.params.put_bool("OnroadCycleRequested", True, block=True)
            owner.stock_monitor = None
    self.state_publish(CS, RD)

    if (self.ioniq6_startup_keepalive() and not self.ci_initialized and
        self.startup_diagnostic_admission(cp=self.CP)):
      self.params.put_bool('ControlsReady', True, block=True)
      self.ci_initialized = True

    initialized = (not any(e.name == EventName.selfdriveInitializing for e in self.sm['onroadEvents']) and
                   self.sm.seen['onroadEvents'])
    if not getattr(self, 'kona_radar_capture', False):
      if not self.CP.passive and initialized:
        if not REPLAY and self.CP.brand == 'volkswagen' and self.CP.openpilotLongitudinalControl and self.aol_replay:
          self.refresh_mqb_engagement(CS)
        self.controls_update(CS, self.sm['carControl'])
      elif self.ioniq6_startup_keepalive():
        self.controls_update(CS, self.sm['carControl'], initialize_only=True)
      elif ((not self.ci_initialized or self.ioniq6_startup_keepalive() or self.gm_startup_keepalive() or self.ev6_startup_keepalive() or
             self.classic_startup_keepalive() or self.torque_ev_startup_keepalive() or self.mixed_startup_keepalive()) and
            self.sm.seen['onroadEvents'] and
            any(e.name == EventName.selfdriveInitializing for e in self.sm['onroadEvents']) and
            (self.ioniq6_startup_keepalive() or self.gm_startup_keepalive() or
             (self.aol_replay and native_bootstrap_supported(self.CP)) or self.ev6_startup_keepalive() or
             self.classic_startup_keepalive() or self.torque_ev_startup_keepalive() or self.mixed_startup_keepalive())):
        self.controls_update(CS, self.sm['carControl'], initialize_only=True)

    radar_can = self._deferred_radar_can
    self._deferred_radar_can = None
    if radar_hold is None:
      self.radar_publish(self.radar_update(radar_can))
    self.initialized_prev = initialized
    self.CS_prev = CS

  def configure_conditional_settings_worker(self):
    self.conditional_settings_worker = None
    if not REPLAY and (getattr(self, 'manual_settings_owner', None) is not None or
                       getattr(self, 'switchback_settings_owner', None) is not None):
      worker = CardSettingsWorker(self.params)
      self.conditional_settings_worker = worker
      if getattr(self, 'manual_settings_owner', None) is not None:
        self.manual_settings_owner = worker.view
      if getattr(self, 'switchback_settings_owner', None) is not None:
        self.switchback_settings_owner = worker.view

  def _vw_lead_distance(self, CC, now_ns):
    radar = self.vw_lead_radar
    if radar is None or not CC.hudControl.leadVisible or not self.CI.CS.upscale_lead_car_signal:
      return 0.
    radar.update(0)
    now_ns = now_ns if REPLAY else time.monotonic_ns()
    if fresh_service(radar, 'radarState', 0, now_ns, max_age_ns=250_000_000):
      lead = radar['radarState'].leadOne
      if lead.present:
        return lead.dRel
    return 0.

  def params_thread(self, evt):
    # Stays on card's core 4 at its RT priority: this thread shares card's GIL, so on a slower or preemptible core it
    # stalls the 100 Hz loop past AOL's 30 ms carState lease (commIssue, routes 97/98). Handoff 0.43
    next_cruise_read = 0.0
    takeover_fallback = None
    if not REPLAY and getattr(getattr(getattr(self, 'CI', None), 'CS', None), 'canfd_radar', None) is not None:
      from openpilot.starpilot.car.honda.takeover_fallback import TakeoverFallback
      takeover_fallback = TakeoverFallback(self.params)
    while not evt.is_set():
      if takeover_fallback is not None:
        takeover_fallback.update(self.CI.CS)
      settings_worker = getattr(self, 'conditional_settings_worker', None)
      if settings_worker is not None:
        settings_worker.refresh(time.monotonic_ns())
      self.experimental_mode = self.params.get_bool("ExperimentalMode") and self.CP.openpilotLongitudinalControl
      if self.aol_card_intent is not None:
        self.aol_card_intent.settings = read_settings(self.params)
      subaru_aol.sync_legacy_card_aol(self)
      now = time.monotonic()
      if now >= next_cruise_read:
        if getattr(self, "volvo_plan", None) is not None:
          self.volvo_plan.signals.reload(now)
        self.is_metric = self.params.get_bool("IsMetric")  # display units and the set speed's start: 1 s is plenty
        self.initial_cruise_speed = self.params.get("InitialCruiseSpeedKph", return_default=True)
        self.v_cruise_helper.low_speed_on_set = self.params.get_bool(LOW_SPEED_CRUISE_ON_SET)
        self.slc_requested_configuration = self.read_slc_configuration()
        if getattr(self, 'slc_transport_available', False):
          self.slc_match_on_engage = self.read_slc_match_on_engage()
        self.v_cruise_helper.intervals = read_cruise_intervals(self.params, self.CP)
        tesla_set_speed_card.refresh(self)
        for name in ('bluepilot_inputs', 'hands_free_cluster_input'):
          source = getattr(self.CI.CC, name, None)
          if source is not None:
            source.refresh_settings()
        pitch_input = getattr(self.CI.CC, 'long_pitch_input', None)
        if pitch_input is not None:
          self.CI.CC.long_pitch = pitch_input.update(time.monotonic_ns())
        next_cruise_read = now + 1.0
      time.sleep(0.1)

  def card_thread(self):
    self.configure_conditional_settings_worker()
    e = threading.Event()
    t = threading.Thread(target=self.params_thread, args=(e, ))
    try:
      t.start()
      while True:
        self.vehicle_startup.check()
        self.step()
        self.rk.monitor_time()
    finally:
      e.set()
      t.join()
      if self.ioniq6_keepalive is not None:
        self.ioniq6_long_lost = True
        self.ioniq6_keepalive.stop()


def main():
  config_realtime_process(4, Priority.CTRL_HIGH)
  # Retain the partially initialized object so its diagnostic worker can be
  # stopped even if construction fails after a confirmed ECU handoff.
  car = Car.__new__(Car)
  try:
    Car.__init__(car)
    car.card_thread()
  finally:
    if getattr(car, 'vehicle_startup', None) is not None:
      try:
        car.prepare_pe_restoration()
      finally:
        car.vehicle_startup.close()
    keepalive = getattr(car, 'ioniq6_keepalive', None)
    if keepalive is not None:
      car.ioniq6_long_lost = True
      keepalive.stop()
    if getattr(car, 'ioniq6_restore_callbacks', None) is not None and not getattr(car, 'ioniq6_restore_attempted', False):
      # This Card is no longer an output owner, even if it had published a
      # qualified CP. Restore stock ECU traffic before a later Card starts.
      # Do not mutate the already published CP or claim stock on failure.
      callbacks = getattr(car, 'ioniq6_restore_callbacks', None)
      if callbacks is not None:
        car.ioniq6_restore_attempted = True
        try:
          restore_bus = getattr(car, 'ioniq6_restore_bus', None)
          if restore_bus is None:
            restore_bus = car.CI.CC.CAN.ECAN
          restored = restore_ioniq6_adas(*callbacks, ecan_bus=restore_bus)
        except Exception:
          restored = False
        if not restored:
          cloudlog.error("Ioniq 6 Card exited; stock SCC restoration unverified")
    if getattr(car, "zerog_radar", None) is not None:
      car.zerog_radar.close()


if __name__ == "__main__":
  main()
