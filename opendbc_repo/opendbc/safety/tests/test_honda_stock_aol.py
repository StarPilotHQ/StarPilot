import unittest

from opendbc.car import structs
from opendbc.can.dbc import DBC
from opendbc.safety.tests.common import CANPackerSafety
from opendbc.safety.tests.libsafety import libsafety_py

libsafety_py.ffi.cdef("extern safety_config current_safety_config;", override=True)


CASES = (
  ("classic-alpha", 20, 2082, 1, "honda_civic_hatchback_ex_2017_can_generated", False, "GEARBOX_AUTO", 4),
  ("classic-alpha-alt", 20, 2083, 1, "acura_rdx_2020_can_generated", False, "GEARBOX_AUTO", 4),
  ("classic-alpha-rdx", 20, 2211, 1, "acura_rdx_2020_can_generated", False, "GEARBOX_AUTO", 4),
  ("nidec-pedal", 1, 544, 0, "honda_civic_touring_2016_can_generated", False, "GEARBOX_CVT", 4),
  ("clarity", 1, 64, 0, "honda_clarity_hybrid_2018_can_generated", False, "GEARBOX_AUTO", 4),
  ("clarity-pedal", 1, 608, 0, "honda_clarity_hybrid_2018_can_generated", False, "GEARBOX_AUTO", 4),
  ("nidec-pedal-alt", 1, 548, 0, "acura_ilx_2016_can_generated", True, "GEARBOX_AUTO", 4),
  ("nidec-pedal-twn", 1, 804, 0, "honda_odyssey_twn_2018_generated", True, "GEARBOX_AUTO", 4),
  ("accord-mvl-stock", 20, 80, 0, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("accord-mvl-stock-alt-brake", 20, 81, 0, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("accord-canfd-alpha", 20, 114, 0, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("accord-canfd-alpha-alt-brake", 20, 115, 0, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("alt-radar-alpha", 20, 1058, 1, "honda_civic_hatchback_ex_2017_can_generated", False, "GEARBOX_AUTO", 4),
  ("alt-radar-alpha-alt-brake", 20, 1059, 1, "acura_rdx_2020_can_generated", False, "GEARBOX_AUTO", 4),
  ("mdx-tja-alpha", 20, 1570, 1, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("mdx-tja-alpha-alt-brake", 20, 1571, 1, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("alt-radar-stock", 20, 0, 1, "honda_civic_hatchback_ex_2017_can_generated", False, "GEARBOX_AUTO", 4),
  ("alt-radar-stock-alt-brake", 20, 1, 1, "acura_rdx_2020_can_generated", False, "GEARBOX_AUTO", 4),
  ("mdx-tja-stock", 20, 512, 1, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("mdx-tja-stock-alt-brake", 20, 513, 1, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("canfd-stock", 20, 16, 0, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("canfd-stock-alt-brake", 20, 17, 0, "honda_common_canfd_generated", False, "GEARBOX_AUTO", 4),
  ("classic", 20, 0, 1, "honda_civic_hatchback_ex_2017_can_generated", False, "GEARBOX_AUTO", 4),
  ("classic-alt-brake", 20, 1, 1, "acura_rdx_2020_can_generated", False, "GEARBOX_AUTO", 4),
  ("nidec", 1, 0, 0, "honda_civic_touring_2016_can_generated", False, "GEARBOX_CVT", 4),
  ("nidec-alt-six-byte-eps", 1, 4, 0, "acura_rdx_2018_can_generated", True, "GEARBOX_AUTO", 8),
  ("nidec-alt-other-eps", 1, 4, 0, "honda_accord_2017_can_ext_generated", True, "GEARBOX_AUTO", 8),
  ("twn", 1, 260, 0, "honda_odyssey_twn_2018_generated", True, "GEARBOX_AUTO", 4),
  ("radarless", 20, 8, 0, "honda_bosch_radarless_generated", False, "GEARBOX_AUTO", 4),
  ("radarless-alt-brake", 20, 9, 0, "honda_bosch_radarless_generated", False, "GEARBOX_AUTO", 4),
  ("radarless-long", 20, 10, 0, "honda_bosch_radarless_generated", False, "GEARBOX_AUTO", 4),
  ("radarless-long-alt-brake", 20, 11, 0, "honda_bosch_radarless_generated", False, "GEARBOX_AUTO", 4),
)


class TestHondaStockAol(unittest.TestCase):
  def test_rx_copy_obeys_actual_workspace_capacity(self):
    safety = libsafety_py.libsafety
    self.assertEqual(safety.set_safety_hooks(structs.CarParams.SafetyModel.noOutput, 0), 0)
    for count in range(10):
      with self.subTest(count=count):
        self.assertTrue(safety.safety_test_honda_rx_capacity(count))
    self.assertFalse(safety.get_controls_allowed())

  def test_configuration_shape_respects_rx_and_bus_bounds(self):
    safety = libsafety_py.libsafety
    for count in (0, 2, 3, 4, 6, 7, 8, 9):
      for bus in (0, 1, 2):
        with self.subTest(count=count, bus=bus):
          self.assertEqual(safety.set_safety_hooks(structs.CarParams.SafetyModel.noOutput, 0), 0)
          admitted = 3 <= count <= 6 and bus <= 1
          length = count + 2 if admitted else count
          expected = (3 if admitted else 0) | (length << 2)
          self.assertEqual(safety.safety_test_honda_configuration_bounds(count, bus), expected)
          self.assertFalse(safety.get_controls_allowed())

  def tearDown(self):
    # Later safety suites configure hooks before init_tests resets shared experience.
    libsafety_py.libsafety.set_alternative_experience(0)

  def configure(self, case, experience=32):
    self.case = case
    _, model, word, self.pt, dbc, self.alt, self.gear_name, self.drive_value = case
    self.safety = libsafety_py.libsafety
    self.debug = self.safety.set_safety_hooks(structs.CarParams.SafetyModel.allOutput, 0) == 0
    self.safety.set_safety_hooks(model, word)
    self.safety.init_tests()
    self.safety.set_alternative_experience(experience)
    self.safety.set_safety_hooks(model, word)
    self.safety.set_timer(1_000_000)
    self.safety.set_aol_test_heartbeat(True)
    self.packer = CANPackerSafety(dbc)
    self.dbc = DBC(dbc)
    self.pedal = model == 1 and word in (544, 548, 608, 804)
    self.scoped = experience == 32 and (word not in (10, 11, 1058, 1059, 1570, 1571, 2082, 2083, 2211, 114, 115) or self.debug)

  def packet(self, name, values, bus=None):
    expected = self.dbc.name_to_msg[name].sigs
    self.assertFalse(set(values) - set(expected), (name, set(values) - set(expected)))
    return self.packer.make_can_msg_safety(name, self.pt if bus is None else bus, values)

  def stream(self, *, main=True, lkas=0, eps=0, gear=None, cruise=0, brake=0, gas=0, omit=None, request=True):
    scm = {"CRUISE_BUTTONS": 0, "CRUISE_SETTING": lkas}
    if self.alt:
      scm["MAIN_ON"] = int(main)
    frames = [
      ("SCM_BUTTONS", self.packet("SCM_BUTTONS", scm)),
      ("ENGINE_DATA", self.packet("ENGINE_DATA", {"XMISSION_SPEED": 30})),
      ("POWERTRAIN_DATA", self.packet("POWERTRAIN_DATA", {"ACC_STATUS": cruise, "PEDAL_GAS": gas, "BRAKE_PRESSED": brake})),
      ("STEER_STATUS", self.packet("STEER_STATUS", {"STEER_STATUS": eps, "STEER_TORQUE_SENSOR": 0})),
      (self.gear_name, self.packet(self.gear_name, {"GEAR_SHIFTER": self.drive_value if gear is None else gear})),
    ]
    if not self.alt:
      frames.insert(0, ("SCM_FEEDBACK", self.packet("SCM_FEEDBACK", {"MAIN_ON": int(main)})))
    if self.case[1] == 1:
      frames.append(("BRAKE_COMMAND", self.packet("BRAKE_COMMAND", {}, 2)))
    elif self.case[2] & 1:
      frames.append(("BRAKE_MODULE", self.packet("BRAKE_MODULE", {"BRAKE_PRESSED": brake})))
    if self.pedal:
      frames.append(("GAS_SENSOR", self.packet("GAS_SENSOR", {"INTERCEPTOR_GAS": 0, "INTERCEPTOR_GAS2": 0, "STATE": 0})))
    for name, frame in frames:
      if name != omit:
        self.assertTrue(self.safety.safety_rx_hook(frame), name)
    if request:
      self.safety.aol_set_host_request(1)

  def normal_engage(self, *, button=3, gas=0, brake=0):
    if self.pedal or (self.debug and self.case[2] in (10, 11, 1058, 1059, 1570, 1571, 2082, 2083, 2211, 114, 115)):
      for value in (button, 0):
        scm = {"CRUISE_BUTTONS": value, "CRUISE_SETTING": 0}
        if self.alt:
          scm["MAIN_ON"] = 1
        self.assertTrue(self.safety.safety_rx_hook(self.packet("SCM_BUTTONS", scm)))
    else:
      self.assertTrue(self.safety.safety_rx_hook(self.packet("POWERTRAIN_DATA", {
        "ACC_STATUS": 1, "PEDAL_GAS": gas, "BRAKE_PRESSED": brake,
      })))

  def press_brake(self):
    alternate = self.case[1] == 20 and bool(self.case[2] & 1)
    name = "BRAKE_MODULE" if alternate else "POWERTRAIN_DATA"
    values = {"BRAKE_PRESSED": 1}
    if not alternate:
      values.update(ACC_STATUS=1, PEDAL_GAS=0)
    self.assertTrue(self.safety.safety_rx_hook(self.packet(name, values)))

  def test_set_after_rejected_resume_retains_lateral_on_cancel(self):
    for case in CASES:
      self.configure(case)
      if not self.scoped or not (self.pedal or (self.case[1] == 20 and self.case[2] & 2)):
        continue
      with self.subTest(case=case[0]):
        self.safety.set_aol_test_heartbeat(False)
        self.stream(request=False)
        self.normal_engage(button=4)
        for tick in range(1, 12):
          self.safety.set_timer(1_000_000 + tick * 100_000)
          self.safety.aol_set_host_request(0)
          self.stream(request=False)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.assertTrue(self.safety.get_controls_allowed())
        self.normal_engage(button=3)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.safety.aol_set_host_request(3)
        self.safety.set_aol_test_heartbeat(True)
        self.assertEqual(self.safety.aol_get_permission_mask(), 3)
        self.normal_engage(button=2)
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertEqual(self.safety.aol_get_permission_mask(), 1)

  def test_cancel_preserves_only_existing_lateral_without_renewing_request(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        if not self.scoped:
          continue
        self.stream()
        self.normal_engage()
        self.safety.aol_set_host_request(3)
        self.assertEqual(self.safety.aol_get_permission_mask(), 3)
        self.safety.set_timer(1_010_000)
        values = {"CRUISE_BUTTONS": 2, "CRUISE_SETTING": 0}
        if self.alt:
          values["MAIN_ON"] = 1
        self.assertTrue(self.safety.safety_rx_hook(self.packet("SCM_BUTTONS", values)))
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertEqual(self.safety.aol_get_request_mask(), 1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 1)
        # Expire the original 1s request, not the later Cancel receipt.
        self.safety.set_timer(1_299_999)
        self.stream(request=False)
        self.safety.set_timer(1_300_001)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_cancel_never_creates_lateral_and_main_still_withdraws_all(self):
    for case in CASES:
      for experience in (0, 32):
        for request in (0, 2, 3):
          with self.subTest(case=case[0], experience=experience, request=request):
            self.configure(case, experience=experience)
            self.stream()
            self.safety.aol_set_host_request(request)
            values = {"CRUISE_BUTTONS": 2, "CRUISE_SETTING": 0}
            if self.alt:
              values["MAIN_ON"] = 1
            self.assertTrue(self.safety.safety_rx_hook(self.packet("SCM_BUTTONS", values)))
            self.assertFalse(self.safety.get_controls_allowed())
            self.assertEqual(self.safety.aol_get_permission_mask(), 0)
            if experience == 0 or request in (0, 2):
              self.assertEqual(self.safety.aol_get_request_mask(), 0)
            self.stream(main=False)
            self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_normal_engagement_then_brake_without_main_or_lkas_gesture(self):
    for case in CASES:
      for button in ((3, 4) if case[2] in (10, 11, 544, 548, 608, 804, 1058, 1059, 1570, 1571, 2082, 2083, 2211, 114, 115) else (3,)):
        for gas in (0, 1):
          with self.subTest(case=case[0], button=button, gas=gas):
            self.configure(case)
            self.stream(gas=gas)
            self.assertEqual(self.safety.aol_get_permission_mask(), 0)
            self.normal_engage(button=button, gas=gas)
            self.assertTrue(self.safety.get_controls_allowed())
            self.safety.aol_set_host_request(3)
            self.assertEqual(self.safety.aol_get_permission_mask(), 3 if self.scoped else 0)
            self.press_brake()
            self.assertFalse(self.safety.get_controls_allowed())
            self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)
            self.safety.aol_set_host_request(0)
            self.assertEqual(self.safety.aol_get_permission_mask(), 0)
            self.safety.aol_set_host_request(3)
            self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)
            self.stream(main=False)
            self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_blocked_normal_edge_is_not_replayed_after_sources_recover(self):
    for case in CASES:
      for blocked in ("eps", "reverse", "brake", "missing", "expired", "request_expired"):
        with self.subTest(case=case[0], blocked=blocked):
          self.configure(case)
          self.stream(eps=7 if blocked == "eps" else 0, gear=2 if blocked == "reverse" else None,
                      brake=int(blocked == "brake"), omit="STEER_STATUS" if blocked == "missing" else None)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          if blocked in ("expired", "request_expired"):
            self.safety.set_timer(1_300_001)
            if blocked == "expired":
              self.safety.aol_set_host_request(1)
            else:
              self.stream(request=False)
          self.normal_engage(brake=int(blocked == "brake"))
          self.safety.set_aol_test_heartbeat(True)
          self.stream(cruise=1)
          self.press_brake()
          self.safety.aol_set_host_request(3)
          self.assertFalse(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_normal_engagement_in_temporary_eps_restores_only_after_recovery(self):
    for case in CASES:
      for eps in (2, 6):
        with self.subTest(case=case[0], eps=eps):
          self.configure(case)
          self.stream(eps=eps)
          self.normal_engage()
          self.assertTrue(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.press_brake()
          self.stream(cruise=1)
          self.assertFalse(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_temporary_eps_during_engagement_keeps_longitudinal(self):
    # Hard driver override: EPS reports 2/6 while engaged; only lateral may drop.
    for case in CASES:
      for eps in (2, 6):
        with self.subTest(case=case[0], eps=eps):
          self.configure(case)
          self.stream()
          self.normal_engage()
          self.safety.aol_set_host_request(3)
          self.assertEqual(self.safety.aol_get_permission_mask(), 3 if self.scoped else 0)
          self.stream(eps=eps, cruise=1, request=False)
          self.assertTrue(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 2 if self.scoped else 0)
          self.stream(cruise=1, request=False)
          self.assertEqual(self.safety.aol_get_permission_mask(), 3 if self.scoped else 0)
          self.stream(eps=7, cruise=1, request=False)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_aol_only_temporary_eps_recovers_without_restart(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        self.arm()
        for eps in (2, 6, 2):
          self.stream(eps=eps)
          self.assertFalse(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.safety.aol_set_host_request(0)
          self.stream()
          self.assertFalse(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_normal_grant_session_loss_before_first_permission_query(self):
    for case in CASES:
      for loss in ("heartbeat", "sources"):
        with self.subTest(case=case[0], loss=loss):
          self.configure(case)
          self.stream()
          self.normal_engage()  # No request/permission query has activated a session yet.
          if loss == "heartbeat":
            self.safety.set_aol_test_heartbeat(False)
          else:
            self.safety.set_timer(1_300_001)
            self.safety.aol_set_host_request(1)  # Isolate stale CAN sources from host expiry.
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.safety.set_aol_test_heartbeat(True)
          self.stream(cruise=1)
          self.press_brake()
          self.safety.aol_set_host_request(3)
          self.assertFalse(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def arm(self):
    self.stream(main=False)
    self.stream(main=True)
    self.stream(main=True, lkas=1)
    self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_validated_sources_and_fresh_gesture(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        self.stream()
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.arm()

  def test_reverse_temporary_eps_and_heartbeat_loss(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        self.arm()
        self.stream(gear=2)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.safety.aol_set_host_request(0)
        self.stream(eps=6)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.stream()
        self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)
        self.safety.set_aol_test_heartbeat(False)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.safety.set_aol_test_heartbeat(True)
        self.stream()
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.stream(lkas=1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_permanent_eps_then_clean_same_batch_does_not_rearm(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        self.arm()
        self.assertTrue(self.safety.safety_rx_hook(self.packet("STEER_STATUS", {"STEER_STATUS": 7})))
        self.assertTrue(self.safety.safety_rx_hook(self.packet("STEER_STATUS", {"STEER_STATUS": 0})))
        self.stream()
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.stream(lkas=1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_selected_eps_or_gear_loss_requires_new_gesture(self):
    for case in CASES:
      for source in ("STEER_STATUS", case[6]):
        with self.subTest(case=case[0], source=source):
          self.configure(case)
          self.arm()
          self.safety.set_timer(1_300_001)
          self.stream(omit=source)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.stream()
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.stream(lkas=1)
          self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_ae0_remains_without_independent_permission(self):
    for case in CASES:
      if case[2] in (260, 804):
        continue
      with self.subTest(case=case[0]):
        self.configure(case, experience=0)
        self.stream(main=False)
        self.stream(main=True, lkas=1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_cold_valid_normal_grant_precedes_engaged_heartbeat(self):
    for case in CASES:
      for button in ((3, 4) if case[2] in (10, 11, 544, 548, 608, 804, 1058, 1059, 1570, 1571, 2082, 2083, 2211, 114, 115) else (3,)):
        with self.subTest(case=case[0], button=button):
          self.configure(case)
          self.safety.set_aol_test_heartbeat(False)
          self.stream(request=False)
          self.normal_engage(button=button)
          self.assertEqual(self.safety.aol_get_request_mask(), 0)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.safety.set_timer(1_010_000)
          self.safety.aol_set_host_request(3)
          self.safety.set_aol_test_heartbeat(True)
          self.assertEqual(self.safety.aol_get_permission_mask(), 3 if self.scoped else 0)
          self.press_brake()
          self.assertFalse(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_prior_session_new_lkas_survives_status_before_request_and_heartbeat(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        self.stream()
        self.normal_engage()
        self.safety.aol_set_host_request(3)
        self.assertEqual(self.safety.aol_get_permission_mask(), 3 if self.scoped else 0)
        self.press_brake()
        self.safety.set_aol_test_heartbeat(False)
        self.safety.aol_set_host_request(0)
        self.safety.set_timer(1_010_000)
        self.stream(cruise=1, request=False)  # New neutral after old session loss.
        self.stream(cruise=1, lkas=1, request=False)
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertEqual(self.safety.aol_get_request_mask(), 0)  # Actual first status order.
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.safety.set_timer(1_020_000)
        self.safety.aol_set_host_request(1)
        self.safety.set_aol_test_heartbeat(True)
        self.assertEqual(self.safety.aol_get_request_mask(), 1 if self.scoped else 0)
        self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)
        self.safety.set_aol_test_heartbeat(False)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)  # Active grant still revoked.
        self.safety.set_aol_test_heartbeat(True)
        self.stream(cruise=1, lkas=1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)  # Held button cannot replay.

  def test_pending_physical_grant_requires_post_gesture_request(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        self.safety.set_aol_test_heartbeat(False)
        self.stream()
        self.safety.set_timer(1_010_000)
        self.stream(lkas=1, request=False)
        self.safety.set_aol_test_heartbeat(True)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)  # Previous request is insufficient.
        self.safety.set_timer(1_020_000)
        self.safety.aol_set_host_request(1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_expired_pending_heartbeat_and_sources_require_new_gesture(self):
    for case in CASES:
      for loss in ("heartbeat_expired", "eps_source", "gear_source", "main_source", "host_expired", "relay", "eps_invalid", "rx_checksum"):
        with self.subTest(case=case[0], loss=loss):
          self.configure(case)
          self.safety.set_aol_test_heartbeat(False)
          self.stream(request=False)
          self.normal_engage()
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.safety.aol_set_host_request(0)
          if loss in ("heartbeat_expired", "eps_source", "gear_source", "main_source", "host_expired"):
            self.safety.set_timer(1_300_001)
            source = {"eps_source": "STEER_STATUS", "gear_source": case[6],
                      "main_source": "SCM_BUTTONS" if self.alt else "SCM_FEEDBACK"}.get(loss)
            self.stream(cruise=1, omit=source, request=False)
            if loss != "host_expired":
              self.safety.aol_set_host_request(0)
          elif loss == "relay":
            self.safety.set_relay_malfunction(True)
          elif loss == "rx_checksum":
            invalid = self.packet("POWERTRAIN_DATA", {"ACC_STATUS": 1})
            invalid.data[7] ^= 1
            self.assertFalse(self.safety.safety_rx_hook(invalid))
          else:
            self.stream(cruise=1, eps=7, request=False)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.safety.set_relay_malfunction(False)
          self.safety.set_aol_test_heartbeat(True)
          self.stream(cruise=1)
          self.press_brake()
          self.safety.aol_set_host_request(3)
          self.assertFalse(self.safety.get_controls_allowed())
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.stream(cruise=0)
          self.normal_engage()
          self.press_brake()
          self.safety.aol_set_host_request(1)
          self.assertEqual(self.safety.aol_get_permission_mask(), 1 if self.scoped else 0)

  def test_pending_grant_clock_wrap_and_deadline(self):
    for case in CASES:
      for delay in (100_000, 300_000, 300_001):
        with self.subTest(case=case[0], delay=delay):
          self.configure(case)
          self.safety.set_timer(0xffff_0000)
          self.safety.set_aol_test_heartbeat(False)
          self.stream(request=False)
          self.stream(lkas=1, request=False)
          self.safety.set_timer((0xffff_0000 + delay) & 0xffff_ffff)
          self.stream(lkas=1, request=False)  # Actual fresh CAN, held level, no new edge.
          self.safety.aol_set_host_request(0)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.safety.set_aol_test_heartbeat(True)
          self.safety.aol_set_host_request(1)
          self.assertEqual(self.safety.aol_get_permission_mask(),
                           int(self.scoped and delay <= 300_000))

  def test_each_eps_status_preserves_only_documented_lateral_states(self):
    for case in CASES:
      for eps in range(16):
        with self.subTest(case=case[0], eps=eps):
          self.configure(case)
          self.arm()
          self.stream(eps=eps)
          tja = case[2] in (512, 513, 1570, 1571)
          active = self.scoped and (eps in (0, 3, 4) or tja and eps == 1)
          self.assertEqual(self.safety.aol_get_permission_mask(), int(active))
          self.assertFalse(self.safety.get_controls_allowed())

  def test_all_gear_values_pause_and_restore_only_in_driving_gears(self):
    for case in CASES:
      for gear in range(16):
        with self.subTest(case=case[0], gear=gear):
          self.configure(case)
          self.arm()
          self.stream(gear=gear)
          driving = gear in ((0, 8) if case[7] == 8 else (4, 7, 10, 11))
          self.assertEqual(self.safety.aol_get_permission_mask(), int(self.scoped and driving))
          self.assertFalse(self.safety.get_controls_allowed())
          self.stream()
          self.assertEqual(self.safety.aol_get_permission_mask(), int(self.scoped))

  def test_normal_grant_checks_each_current_eps_state(self):
    for case in CASES:
      for eps in range(16):
        with self.subTest(case=case[0], eps=eps):
          self.configure(case)
          self.stream(eps=eps)
          self.normal_engage()
          self.safety.aol_set_host_request(3)
          tja = case[2] in (512, 513, 1570, 1571)
          lateral = eps in (0, 3, 4) or tja and eps == 1
          known = lateral or eps in (2, 6)
          self.assertEqual(self.safety.aol_get_permission_mask(), (3 if lateral else 2 if known else 0) if self.scoped else 0)
          self.press_brake()
          self.assertEqual(self.safety.aol_get_permission_mask(), int(self.scoped and lateral))

  def test_native_pair_accessors_reject_every_unbounded_index(self):
    self.configure(CASES[0])
    self.assertFalse(self.safety.safety_test_honda_aol_unconfigured_sources())
    for index in range(256):
      with self.subTest(index=index):
        self.assertEqual(self.safety.safety_test_honda_aol_pair_index(index, False), index if index < 7 else -1)
        self.assertEqual(self.safety.safety_test_honda_aol_pair_index(index, True), index + 1 if index < 7 else -1)

  def test_native_source_deadlines_independently_of_outer_rx_health(self):
    for case in CASES:
      self.configure(case)
      if not self.scoped:
        continue
      self.arm()
      for source in range(4):
        limit = 200_000 if source == 3 else 300_000
        for age in (0, limit - 1, limit, limit + 1):
          with self.subTest(case=case[0], source=source, age=age):
            expected = age <= limit or source == 3 and not self.pedal
            self.assertEqual(self.safety.safety_test_honda_aol_source_age(source, age, True), expected)
        if source != 2:
          with self.subTest(case=case[0], source=source, seen=False):
            self.assertEqual(self.safety.safety_test_honda_aol_source_age(source, 0, False), source == 3 and not self.pedal)
        self.assertEqual(self.safety.aol_get_permission_mask(), 1)

  def test_main_alone_grants_without_lkas_gesture(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        self.stream(main=False, lkas=0)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.stream(main=True, lkas=0)
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertEqual(self.safety.aol_get_permission_mask(), int(self.scoped))
        self.stream(main=False, lkas=0)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.stream(main=True, lkas=0)
        self.assertEqual(self.safety.aol_get_permission_mask(), int(self.scoped))

  def test_each_profile_keeps_its_exact_required_rx_alternatives(self):
    for case in CASES:
      with self.subTest(case=case[0]):
        self.configure(case)
        if not self.scoped:
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          continue
        config = self.safety.current_safety_config
        self.assertLessEqual(config.rx_checks_len, 8)
        self.assertGreaterEqual(config.rx_checks_len, 6)
        model, word = case[1:3]
        primary_eps = (model == 1 and word in (260, 804)) or (model == 20 and word in (16, 17, 80, 81, 114, 115, 512, 513, 1058, 1059, 1570, 1571))
        primary_gear = model == 20 and word in (16, 17, 80, 81, 114, 115, 512, 513, 1058, 1059, 1570, 1571)
        expected = [
          [(0x18F, self.pt, 7), (0, 0, 0) if primary_eps else (0x18F, self.pt, 6),
           (0, 0, 0) if primary_eps else (0x190, self.pt, 5)],
          [(0x191, self.pt, 8), (0x1A3, self.pt, 8), (0, 0, 0) if primary_gear else (0x188, self.pt, 6)],
        ]
        for row, wanted in zip(range(config.rx_checks_len - 2, config.rx_checks_len), expected, strict=True):
          actual = [(int(msg.addr), int(msg.bus), int(msg.len)) for msg in config.rx_checks[row].msg]
          self.assertEqual(actual, wanted)
        buttons = config.rx_checks[0].msg
        self.assertEqual([(int(msg.addr), int(msg.bus), int(msg.len)) for msg in buttons],
                         [(0x1A6 if self.alt else 0x296, self.pt, 8 if self.alt else 4), (0, 0, 0), (0, 0, 0)])

  def test_legacy_longitudinal_owner_keeps_host_age_and_axis_boundaries(self):
    for word in (34, 35, 163):
      for request in (1, 2, 3):
        with self.subTest(word=word, request=request):
          self.configure(('legacy-long', 20, word, 1, 'honda_civic_hatchback_ex_2017_can_generated', False, 'GEARBOX_AUTO', 4))
          self.stream(request=False)
          if not self.debug:
            self.safety.aol_set_host_request(request)
            self.assertEqual(self.safety.aol_get_permission_mask(), 0)
            continue
          for button in (3, 0):
            self.assertTrue(self.safety.safety_rx_hook(self.packet('SCM_BUTTONS', {'CRUISE_BUTTONS': button})))
          self.assertTrue(self.safety.get_controls_allowed())
          self.safety.aol_set_host_request(request)
          self.assertEqual(self.safety.aol_get_permission_mask(), request)
          self.safety.set_timer(1_300_000)
          self.stream(cruise=1, request=False)
          self.assertEqual(self.safety.aol_get_request_mask(), request)
          self.assertEqual(self.safety.aol_get_permission_mask(), request)
          self.safety.set_timer(1_300_001)
          self.stream(cruise=1, request=False)
          self.assertEqual(self.safety.aol_get_request_mask(), 0)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)


class TestHondaManualAol(unittest.TestCase):
  """The manual Fit (word 1028 = NIDEC_ALT | NIDEC_MANUAL): no gearbox message, 0x1A6 REVERSE_LIGHT is the gear source."""
  WORDS = (1028,)

  packet = TestHondaStockAol.packet
  configure = TestHondaStockAol.configure
  tearDown = TestHondaStockAol.tearDown

  def setup_word(self, word, experience=32):
    self.configure(("manual", 1, word, 0, "acura_ilx_2016_can_generated", True, None, None), experience)

  def stream(self, *, main=True, lkas=0, reverse=0, eps=0, cruise=0, brake=0, omit=None):
    frames = [
      ("SCM_BUTTONS", {"CRUISE_SETTING": lkas, "MAIN_ON": int(main), "REVERSE_LIGHT": reverse}, 0),
      ("ENGINE_DATA", {"XMISSION_SPEED": 30}, 0),
      ("POWERTRAIN_DATA", {"ACC_STATUS": cruise, "BRAKE_PRESSED": brake}, 0),
      ("STEER_STATUS", {"STEER_STATUS": eps}, 0),
      ("BRAKE_COMMAND", {}, 2),
    ]
    for name, values, bus in frames:
      if name != omit:
        self.assertTrue(self.safety.safety_rx_hook(self.packet(name, values, bus)), name)
    self.safety.aol_set_host_request(1)

  def arm(self):
    self.stream(main=False)
    self.stream(main=True)
    self.assertEqual(self.safety.aol_get_permission_mask(), 1)

  def test_grants_without_a_gearbox_message(self):
    for word in self.WORDS:
      with self.subTest(word=word):
        self.setup_word(word)
        self.stream()
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)   # no gesture yet
        self.arm()
        config = self.safety.current_safety_config
        addrs = {int(m.addr) for i in range(config.rx_checks_len) for m in config.rx_checks[i].msg}
        self.assertFalse(addrs & {0x191, 0x1A3, 0x188})
        self.assertIn(0x18F, addrs)

  def test_late_gearbox_contradicts_manual_until_reconfiguration(self):
    for address in (0x191, 0x1A3):
      self.setup_word(1028)
      self.arm()
      self.safety.safety_rx_hook(libsafety_py.make_CANPacket(address, 1, bytes(8)))
      self.assertEqual(self.safety.aol_get_permission_mask(), 1)
      self.safety.safety_rx_hook(libsafety_py.make_CANPacket(address, 0, bytes(8)))
      self.assertEqual(self.safety.aol_get_permission_mask(), 0)
      self.stream(main=False)
      self.stream(main=True)
      self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_automatic_word_still_needs_its_gearbox_message(self):
    for word in (4,):
      with self.subTest(word=word):
        self.setup_word(word)
        self.stream(main=False)
        self.stream(main=True)
        self.stream(lkas=1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_reverse_withholds_and_forward_restores(self):
    for word in self.WORDS:
      with self.subTest(word=word):
        self.setup_word(word)
        self.stream(main=False)
        self.stream(main=True, reverse=1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.stream()
        self.assertEqual(self.safety.aol_get_permission_mask(), 1)
        self.stream(reverse=1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.stream()
        self.assertEqual(self.safety.aol_get_permission_mask(), 1)

  def test_cruise_dropout_keeps_lateral_only(self):
    for word in self.WORDS:
      with self.subTest(word=word):
        self.setup_word(word)
        self.stream()
        self.stream(cruise=1)
        self.assertTrue(self.safety.get_controls_allowed())
        self.assertEqual(self.safety.aol_get_permission_mask(), 1)
        self.stream(cruise=0, brake=1)
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertEqual(self.safety.aol_get_permission_mask(), 1)

  def test_main_off_eps_fault_and_heartbeat_withdraw(self):
    for word in self.WORDS:
      for loss in ("main", "eps", "heartbeat"):
        with self.subTest(word=word, loss=loss):
          self.setup_word(word)
          self.arm()
          if loss == "heartbeat":
            self.safety.set_aol_test_heartbeat(False)
          else:
            self.stream(main=loss != "main", eps=7 if loss == "eps" else 0)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)

  def test_stale_reverse_or_eps_source_needs_a_new_gesture(self):
    for word in self.WORDS:
      for source in ("SCM_BUTTONS", "STEER_STATUS"):
        with self.subTest(word=word, source=source):
          self.setup_word(word)
          self.arm()
          self.safety.set_timer(1_300_001)
          self.stream(omit=source)
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.stream()
          self.assertEqual(self.safety.aol_get_permission_mask(), 0)
          self.stream(lkas=1)
          self.assertEqual(self.safety.aol_get_permission_mask(), 1)

  def test_unmarked_word_has_no_aol(self):
    for word in self.WORDS:
      with self.subTest(word=word):
        self.setup_word(word, experience=0)
        self.stream(main=False)
        self.stream(main=True)
        self.stream(lkas=1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
