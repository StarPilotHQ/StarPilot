"""Fresh control axes drive the existing large and compact onroad indicators."""

from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from openpilot.starpilot.ui.raylib import rl

from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.starpilot.conditional_mode.preferences import SavedPreferences, encode_preferences
from openpilot.starpilot.ui import onroad
from openpilot.starpilot.ui.onroad import axis_status_color, clock_text, driving_mode_description
from openpilot.starpilot.ui.onroad_customization import MODE_WIDGET
from openpilot.starpilot.ui.onroad_compact_widgets import CompactHudRenderer, MiciSidebarWidgets
from openpilot.starpilot.ui.onroad_large_widgets import CurrentSpeedHud
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert, OnroadInput
from openpilot.starpilot.ui.onroad_torque import TorqueBarWidget
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.preview_shell import reference_onroad
from openpilot.starpilot.ui.runtime_snapshot import RuntimeSnapshotAdapter
from openpilot.starpilot.ui.shell import ShellMode
from openpilot.starpilot.ui.tests.test_runtime_snapshot import NOW, vehicle_ui
from openpilot.starpilot.ui.tests.test_onroad_torque_draw import record_gpu


def rgba(color: rl.Color) -> tuple[int, int, int, int]:
  return color.r, color.g, color.b, color.a


class TestOnroadAxes(unittest.TestCase):
  def setUp(self):
    for name in ('draw_rectangle_rounded', 'draw_rectangle_rounded_lines_ex', 'draw_circle', 'draw_ring'):
      self.enterContext(patch('openpilot.starpilot.ui.speed_limit_widget.rl.' + name, new_callable=Mock))
    for name in ('circle', 'arrow', 'outline', 'button'):
      self.enterContext(patch('openpilot.starpilot.ui.speed_limit_shapes.SpeedLimitShapes.' + name, new_callable=Mock))
    self.ui = vehicle_ui(self.enterContext(TemporaryDirectory()),
                         carFingerprint='', openpilotLongitudinalControl=True, pcmCruise=False)
    car = self.ui.sm["carState"]
    car.brakePressed = False
    car.canValid = True
    car.canTimeout = False
    car.cruiseState = NS(enabled=False)
    self.ui.sm["selfdriveState"].enabled = True
    self.ui.sm.put("controlsState", NS(longControlState="pid"))
    self.adapter = RuntimeSnapshotAdapter(self.ui)

  def state(self, lateral: bool, longitudinal: bool):
    control = self.ui.sm["carControl"]
    control.latActive = lateral
    control.longActive = longitudinal
    return self.adapter.build(ShellMode.ONROAD, now_ns=NOW).onroad

  def publish_latch(self, armed=True, **changes):
    from openpilot.starpilot.aol.wire import IntentState, encode_intent
    intent = IntentState('card-ui', 1, NOW, NOW, NOW + 200_000_000, False, True, False, True, armed)
    self.ui.sm.put('aolIntentWire', encode_intent(replace(intent, **changes)))

  def test_older_bolt_pedal_in_drive_displays_lateral_without_speed_control(self):
    from opendbc.car.gm.tests.test_bolt_pedal import params
    from opendbc.car.gm.values import CAR

    for candidate in (CAR.CHEVROLET_BOLT_CC_2017, CAR.CHEVROLET_BOLT_CC_2018_2021, CAR.CHEVROLET_BOLT_CC_2022_2023):
      self.ui.CP = params(candidate, pedal=True)
      for gear in ('drive', 'low'):
        with self.subTest(candidate=candidate, gear=gear):
          self.ui.sm['carState'].gearShifter = gear
          state = self.state(True, True)
          self.assertTrue(state.lateral_active)
          self.assertEqual(state.longitudinal_active, gear == 'low' or candidate == CAR.CHEVROLET_BOLT_CC_2022_2023)

  def test_armed_latch_keeps_intent_but_not_active_color_when_steering_pauses(self):
    self.ui.aol_runtime = True
    self.publish_latch()
    for brand in ('hyundai', 'gm', 'toyota', 'ford', 'honda'):
      self.ui.CP.brand = brand
      for speed, gear in ((0, 'drive'), (2, 'drive'), (0, 'reverse')):
        with self.subTest(brand=brand, speed=speed, gear=gear):
          self.ui.sm['carState'].vEgo = speed
          self.ui.sm['carState'].gearShifter = gear
          paused = self.state(False, False)
          self.assertTrue(getattr(paused, "aol_latched", False))
          self.assertFalse(paused.lateral_active or paused.longitudinal_active or paused.engaged)
          self.assertEqual(rgba(axis_status_color(paused)), (18, 40, 57, 255))
    self.publish_latch(False)
    self.assertFalse(self.state(False, False).aol_latched)
    self.assertEqual(rgba(axis_status_color(self.state(False, False))), (18, 40, 57, 255))

  def test_ev6_hda1_alpha_brake_hold_shows_armed_only_with_fresh_latch(self):
    from opendbc.car.hyundai.tests.test_ev6_hda1_long_aol import camera_params
    self.ui.aol_runtime = True
    cp = camera_params(alpha=True)
    cp.safetyConfigs[-1].safetyParam |= 0x800
    cp.alternativeExperience = 32
    self.ui.CP = cp
    self.ui.sm['selfdriveState'].enabled = False
    car = self.ui.sm['carState']
    car.brakePressed = car.standstill = True
    car.vEgo, car.gearShifter = 0., 'drive'
    car.steerFaultTemporary = car.steerFaultPermanent = car.accFaulted = False
    self.publish_latch()
    stopped = self.state(False, False)
    self.assertTrue(stopped.aol_armed_at_stop)
    self.assertFalse(stopped.engaged or stopped.lateral_active or stopped.longitudinal_active)
    self.assertEqual(rgba(onroad.displayed_edge_color(onroad.compact_edge_state(stopped))), (10, 100, 98, 255))
    self.assertEqual(driving_mode_description(stopped), 'AOL Armed')
    for field, value in (('standstill', False), ('gearShifter', 'park'), ('canValid', False), ('canTimeout', True),
                         ('steerFaultTemporary', True), ('steerFaultPermanent', True), ('accFaulted', True)):
      old = getattr(car, field)
      setattr(car, field, value)
      with self.subTest(field=field):
        self.assertFalse(self.state(False, False).aol_armed_at_stop)
      setattr(car, field, old)
    self.publish_latch(False)
    self.assertFalse(self.state(False, False).aol_armed_at_stop)
    self.publish_latch()
    self.ui.sm.logMonoTime['aolIntentWire'] -= 300_000_000
    self.assertFalse(self.state(False, False).aol_armed_at_stop)
    self.ui.CP = camera_params(alpha=False)
    self.publish_latch()
    self.assertFalse(self.state(False, False).aol_armed_at_stop)

  def test_subaru_armed_stop_has_distinct_standby_border_without_active_axes(self):
    self.ui.aol_runtime = True
    self.ui.CP.brand = 'subaru'
    car = self.ui.sm['carState']
    car.vEgo, car.standstill, car.gearShifter = 0, True, 'drive'
    car.steerFaultTemporary = car.steerFaultPermanent = car.accFaulted = False
    self.publish_latch()
    stopped = self.state(False, False)
    self.assertTrue(stopped.aol_armed_at_stop)
    self.assertFalse(stopped.engaged or stopped.lateral_active or stopped.longitudinal_active)
    self.assertEqual(rgba(axis_status_color(stopped)), (10, 100, 98, 255))
    self.assertEqual(driving_mode_description(stopped), 'AOL Armed')
    self.assertNotEqual(rgba(axis_status_color(stopped)), rgba(axis_status_color(self.state(True, False))))
    for field, value in (('standstill', False), ('gearShifter', 'reverse'), ('canValid', False), ('steerFaultTemporary', True)):
      old = getattr(car, field)
      setattr(car, field, value)
      with self.subTest(field=field):
        self.assertFalse(self.state(False, False).aol_armed_at_stop)
        self.assertEqual(rgba(axis_status_color(self.state(False, False))), (18, 40, 57, 255))
      setattr(car, field, old)
    self.publish_latch(False)
    self.assertFalse(self.state(False, False).aol_armed_at_stop)

  def test_legacy_2025_armed_stop_covers_creep_threshold_and_manumatic(self):
    self.ui.aol_runtime = True
    self.ui.CP.brand = 'subaru'
    self.ui.CP.minSteerSpeed = 0.0
    car = self.ui.sm['carState']
    car.steerFaultTemporary = car.steerFaultPermanent = car.accFaulted = False
    self.publish_latch()
    for fingerprint in ('SUBARU_LEGACY_2025', 'SUBARU_IMPREZA_2025', 'SUBARU_CROSSTREK_2025'):
      self.ui.CP.carFingerprint = fingerprint
      for gear in ('drive', 'manumatic'):
        car.gearShifter = gear
        car.standstill = False
        for speed, expected_stop in ((0.0, True), (0.2, True), (0.3, True), (0.35, False)):
          car.vEgo = speed
          with self.subTest(fingerprint=fingerprint, gear=gear, speed=speed):
            st = self.state(False, False)
            self.assertEqual(st.aol_armed_at_stop, expected_stop)
            expected_color = (10, 100, 98, 255) if expected_stop else (18, 40, 57, 255)
            self.assertEqual(rgba(axis_status_color(st)), expected_color)

    self.ui.CP.carFingerprint = 'SUBARU_OUTBACK_2023'
    for gear, standstill, speed, expected_stop in (
      ('drive', False, 0.2, False),
      ('manumatic', True, 0.0, False),
      ('drive', True, 0.0, True),
    ):
      car.gearShifter = gear
      car.standstill = standstill
      car.vEgo = speed
      with self.subTest(car='SUBARU_OUTBACK_2023', gear=gear, standstill=standstill, speed=speed):
        self.assertEqual(self.state(False, False).aol_armed_at_stop, expected_stop)

  def test_missing_model_cannot_show_armed_aol_as_active_steering(self):
    self.ui.aol_runtime = True
    self.publish_latch()
    self.ui.sm.valid["modelV2"] = False
    current = self.state(False, False)
    self.assertTrue(current.aol_latched)
    self.assertFalse(current.lateral_active)
    self.assertEqual(rgba(axis_status_color(current)), (18, 40, 57, 255))
    self.assertEqual(rgba(axis_status_color(self.state(True, False))), (10, 186, 181, 255))

  def test_cleared_latch_does_not_borrow_previous_active_steering_color(self):
    self.ui.aol_runtime = True
    self.publish_latch()
    self.assertEqual(rgba(axis_status_color(self.state(True, False))), (10, 186, 181, 255))
    self.publish_latch(False)
    current = self.state(True, False)
    self.assertFalse(current.aol_latched)
    self.assertTrue(current.lateral_active)
    self.assertEqual(driving_mode_description(current), "Disengaged")
    self.assertEqual(rgba(axis_status_color(current)), (18, 40, 57, 255))

  def test_latch_display_requires_fresh_current_drive_valid_qualified_intent(self):
    self.ui.aol_runtime = True
    for changes in ({'settingsQualified': False}, {'producerSessionId': ''}, {'sequence': 0},
                    {'observedMonoTime': NOW + 1}, {'carStateLogMonoTime': NOW - 1},
                    {'validUntilMonoTime': NOW - 1}, {'lateralArmed': False}):
      self.publish_latch(**changes)
      self.assertFalse(self.state(False, False).aol_latched, changes)
    self.ui.sm.put('aolIntentWire', b'invalid')
    self.assertFalse(self.state(False, False).aol_latched)
    self.publish_latch()
    self.assertTrue(self.state(False, False).aol_latched)
    for flag in (self.ui.sm.valid, self.ui.sm.alive):
      flag['aolIntentWire'] = False
      self.assertFalse(self.state(False, False).aol_latched)
      flag['aolIntentWire'] = True
    self.ui.sm.recv_frame['aolIntentWire'] = self.ui.started_frame
    self.assertFalse(self.state(False, False).aol_latched)
    self.publish_latch()
    self.assertTrue(self.adapter.build(ShellMode.ONROAD, now_ns=NOW + 150_000_000).onroad.aol_latched)
    self.assertFalse(self.adapter.build(ShellMode.ONROAD, now_ns=NOW + 201_000_000).onroad.aol_latched)
    self.ui.aol_runtime = False
    self.assertFalse(self.state(False, False).aol_latched)

  def test_four_axis_modes_drive_border_max_and_compact_wheel(self):
    colors = {(False, False): (18, 40, 57, 255), (True, False): (10, 186, 181, 255),
              (False, True): (255, 105, 180, 255), (True, True): (22, 127, 64, 255)}
    for (lateral, longitudinal), expected in colors.items():
      with self.subTest(lateral=lateral, longitudinal=longitudinal):
        state = self.state(lateral, longitudinal)
        self.assertEqual((state.lateral_active, state.longitudinal_active), (lateral, longitudinal))
        self.assertEqual(rgba(axis_status_color(state)), expected)
        fonts = Mock(profile=Profile.LARGE)
        fonts.measure.return_value = NS(width=20, height=10)
        fonts.vertical_ink.return_value = (0, 10)
        fonts.horizontal_ink.return_value = (0, 20)
        with patch("openpilot.starpilot.ui.onroad_large_widgets.draw_control_card"), patch.object(rl, "draw_line_ex"), \
             patch.object(rl, "draw_rectangle"), patch("openpilot.starpilot.ui.horizon.label") as hlabel:
          CurrentSpeedHud(fonts).render(rl.Rectangle(30, 30, 1800, 1020), state)
        label_color = hlabel.call_args_list[0].args[-1]
        self.assertEqual(rgba(label_color), (255, 255, 255, 255))
        fonts.profile = Profile.COMPACT
        compact = CompactHudRenderer(fonts, Path("/unused"))
        compact._wheel = rl.Texture()
        with patch.object(compact, "prepare"), patch("openpilot.starpilot.ui.onroad_compact_widgets.rl.draw_texture_pro"), \
             patch("openpilot.starpilot.ui.onroad_compact_widgets.rl.draw_circle_gradient"):
          compact.render(state)
          compact.render(replace(state, observed_ns=state.observed_ns + 20_000_000))
        self.assertEqual(compact._wheel_alpha.x > 0, lateral)
        self.assertEqual(compact._set_speed_alpha.x > 0, longitudinal)

  def test_pedal_override_keeps_cruise_display_and_uses_gray_border(self):
    self.ui.sm['carState'].gasPressed = True
    self.ui.sm['selfdriveState'].state = 'overriding'
    state = self.state(True, False)
    self.assertTrue(state.longitudinal_overridden)
    self.assertTrue(state.driver_override_active)
    self.assertTrue(self.state(False, False).driver_override_active)
    self.assertTrue(state.cruise_active)
    self.assertTrue(state.lateral_active)
    self.assertEqual(rgba(axis_status_color(state)), (145, 155, 149, 255))
    self.ui.sm['carState'].gasPressed = False
    self.assertFalse(self.state(True, False).longitudinal_overridden)
    self.ui.sm['carState'].gasPressed = True
    self.ui.sm['selfdriveState'].enabled = False
    self.assertFalse(self.state(True, False).longitudinal_overridden)
    self.ui.sm['selfdriveState'].enabled = True
    self.ui.sm.logMonoTime['selfdriveState'] = NOW - 300_000_000
    self.assertFalse(self.state(True, False).longitudinal_overridden)

  def test_initial_aol_steering_handoff_ends_on_release(self):
    car = self.ui.sm['carState']
    car.steeringPressed = True
    cyan, gray = (10, 186, 181, 255), (145, 155, 149, 255)
    for from_engaged in (False, True):
      with self.subTest(from_engaged=from_engaged):
        self.state(from_engaged, from_engaged)
        for _ in range(2):
          held = self.state(True, False)
          self.assertTrue(held.driver_override_active)
          self.assertEqual(rgba(onroad.displayed_edge_color(held)), cyan)
        warning = replace(held, alert=OnroadAlert(size=AlertSize.FULL, critical=True))
        self.assertEqual(rgba(onroad.displayed_edge_color(warning)), (18, 40, 57, 255))
        car.steeringPressed = False
        self.assertEqual(rgba(onroad.displayed_edge_color(self.state(True, False))), cyan)
        car.steeringPressed = True
        self.assertEqual(rgba(onroad.displayed_edge_color(self.state(True, False))), gray)

  def test_first_observation_inside_aol_is_not_a_handoff(self):
    self.ui.sm['carState'].steeringPressed = True
    self.assertEqual(rgba(onroad.displayed_edge_color(self.state(True, False))), (145, 155, 149, 255))

  def test_set_with_gas_held_uses_the_mode_border_until_first_lift(self):
    from openpilot.starpilot.ui.onroad import displayed_edge_color
    car = self.ui.sm['carState']
    car.gasPressed = True
    self.ui.sm['selfdriveState'].enabled = False
    self.assertEqual(rgba(displayed_edge_color(self.state(True, False))), (10, 186, 181, 255))
    self.ui.sm['selfdriveState'].enabled = True
    self.ui.sm['selfdriveState'].state = 'overriding'
    for long_active in (False, True, False):
      held = self.state(True, long_active)
      self.assertTrue(held.driver_override_active)
      self.assertEqual(rgba(displayed_edge_color(held)), (22, 127, 64, 255))
    car.steeringPressed = True
    self.assertEqual(rgba(displayed_edge_color(self.state(True, False))), (145, 155, 149, 255))
    car.gasPressed = car.steeringPressed = False
    self.assertEqual(rgba(displayed_edge_color(self.state(True, True))), (22, 127, 64, 255))
    car.gasPressed = True
    self.assertEqual(rgba(displayed_edge_color(self.state(True, False))), (145, 155, 149, 255))
    self.ui.sm['selfdriveState'].enabled = False
    self.assertEqual(rgba(displayed_edge_color(self.state(True, False))), (10, 186, 181, 255))
    self.ui.sm['selfdriveState'].enabled = True
    self.assertEqual(rgba(displayed_edge_color(self.state(True, False))), (22, 127, 64, 255))

  def test_driver_inputs_only_gray_their_active_axis_and_clear_on_release(self):
    car = self.ui.sm['carState']
    gray, blue, cyan, pink = (145, 155, 149, 255), (18, 40, 57, 255), (10, 186, 181, 255), (255, 105, 180, 255)
    for lateral, longitudinal, colors in ((False, False, (blue, blue, blue)), (True, False, (cyan, gray, gray)),
                                           (False, True, (gray, pink, gray)), (True, True, (gray, gray, gray))):
      self.ui.sm['selfdriveState'].enabled = longitudinal
      for (gas, steering), color in zip(((True, False), (False, True), (True, True)), colors, strict=True):
        with self.subTest(lateral=lateral, longitudinal=longitudinal, gas=gas, steering=steering):
          car.gasPressed, car.steeringPressed = gas, steering
          state = self.state(lateral, longitudinal)
          self.assertEqual(state.driver_override_active, color == gray)
          self.assertEqual((state.lateral_active, state.longitudinal_active), (lateral, longitudinal))
          self.assertFalse(state.longitudinal_overridden)
          self.assertEqual(state.cruise_active, longitudinal)
          self.assertEqual(rgba(axis_status_color(state)), color)
          car.gasPressed = car.steeringPressed = False
          released = self.state(lateral, longitudinal)
          self.assertFalse(released.driver_override_active)
          self.assertNotEqual(rgba(axis_status_color(released)), (145, 155, 149, 255))

  def test_driver_override_requires_valid_current_sources(self):
    car = self.ui.sm['carState']
    self.ui.sm['selfdriveState'].enabled = False
    for field in ('gasPressed', 'steeringPressed'):
      with self.subTest(field=field):
        longitudinal = field == 'gasPressed'
        setattr(car, field, True)
        self.assertTrue(self.state(True, longitudinal).driver_override_active)
        for service in ('carState', 'carControl'):
          self.ui.sm.logMonoTime[service] = NOW - 300_000_000
          self.assertFalse(self.state(True, longitudinal).driver_override_active)
          self.ui.sm.logMonoTime[service] = NOW
        for valid, timeout in ((False, False), (True, True)):
          car.canValid, car.canTimeout = valid, timeout
          self.assertFalse(self.state(True, longitudinal).driver_override_active)
        car.canValid, car.canTimeout = True, False
        setattr(car, field, False)

  def test_independent_long_request_distinguishes_pause_from_pedal_override(self):
    self.ui.aol_runtime = True
    self.publish_latch()
    self.ui.sm['selfdriveState'].state = 'overriding'
    axis = NS(qualified=True, sessionId='ui-axis', observedMonoTime=NOW, validUntilMonoTime=NOW + 30_000_000,
              nativeAcknowledged=True, desiredLongitudinal=False)
    self.ui.sm.put('aolAxisState', axis)
    car = self.ui.sm['carState']
    for requested, gas, steering, gray, pedal in (
        (False, False, False, False, False), (False, True, False, False, False),
        (False, False, True, True, False), (False, True, True, True, False),
        (True, False, False, False, False), (True, True, False, True, True),
        (True, False, True, True, False), (True, True, True, True, True)):
      with self.subTest(requested=requested, gas=gas, steering=steering):
        axis.desiredLongitudinal = requested
        car.gasPressed, car.steeringPressed = gas, steering
        state = self.state(True, False)
        self.assertEqual(state.longitudinal_overridden, pedal)
        self.assertEqual(state.driver_override_active, gray)
        self.assertEqual(state.cruise_active, pedal)
        self.assertEqual(driving_mode_description(state), 'ACC - Override' if pedal else 'Always On Lateral')
        self.assertEqual(rgba(axis_status_color(state)), (145, 155, 149, 255) if gray else (10, 186, 181, 255))

  def test_independent_pedal_override_requires_current_axis_request(self):
    self.ui.aol_runtime = True
    self.ui.sm['selfdriveState'].state = 'overriding'
    self.ui.sm['carState'].gasPressed = True
    self.assertFalse(self.state(True, False).longitudinal_overridden)
    axis = NS(qualified=True, sessionId='ui-axis', observedMonoTime=NOW, validUntilMonoTime=NOW + 30_000_000,
              nativeAcknowledged=True, desiredLongitudinal=True)
    self.ui.sm.put('aolAxisState', axis)
    self.assertTrue(self.state(True, False).longitudinal_overridden)
    for field, value in (('qualified', False), ('sessionId', ''), ('nativeAcknowledged', False), ('desiredLongitudinal', False)):
      with self.subTest(field=field):
        original = getattr(axis, field)
        setattr(axis, field, value)
        state = self.state(True, False)
        self.assertFalse(state.longitudinal_overridden or state.driver_override_active or state.cruise_active)
        setattr(axis, field, original)
    self.ui.sm.logMonoTime['aolAxisState'] = NOW - 60_000_000
    self.assertTrue(self.state(True, False).longitudinal_overridden,
                    'a late UI frame past the 30 ms control window does not blink the override edge')
    for stamp in (NOW + 1, NOW - 201_000_000):
      self.ui.sm.logMonoTime['aolAxisState'] = stamp
      self.assertFalse(self.state(True, False).longitudinal_overridden)
    self.ui.sm.logMonoTime['aolAxisState'] = NOW
    self.ui.sm.recv_frame['aolAxisState'] = self.ui.started_frame
    self.assertFalse(self.state(True, False).longitudinal_overridden)
    self.ui.sm.recv_frame['aolAxisState'] = self.ui.started_frame + 1
    for flags in (self.ui.sm.valid, self.ui.sm.alive):
      flags['aolAxisState'] = False
      self.assertFalse(self.state(True, False).longitudinal_overridden)
      flags['aolAxisState'] = True
    self.assertTrue(self.state(True, False).longitudinal_overridden)

  def test_traffic_returns_after_conditional_stop_without_changing_intent(self):
    from openpilot.starpilot.ui.conditional_status import ConditionalDisplay

    traffic = replace(self.state(True, True), traffic_mode=True)
    stopping = replace(traffic, conditional_effective=ConditionalDisplay(ModeChoice.CEM, True, 'cem_stop', 8, 'test', 1))
    self.assertEqual(rgba(axis_status_color(traffic)), (201, 34, 49, 255))
    for _ in range(3):
      self.assertEqual(rgba(axis_status_color(stopping)), (218, 111, 37, 255))
      self.assertTrue(stopping.traffic_mode)
      self.assertEqual(rgba(axis_status_color(traffic)), (201, 34, 49, 255))
      self.assertTrue(traffic.traffic_mode)
    self.assertEqual(rgba(axis_status_color(replace(stopping, longitudinal_overridden=True))), (145, 155, 149, 255))

  def test_display_lead_includes_selected_secondary_without_changing_primary_bit(self):
    sm = self.ui.sm
    plan = NS(aTarget=-.35, hasLead=False, shouldStop=False, longitudinalPlanSource='lead1')
    sm.put('longitudinalPlan', plan)
    self.assertTrue(self.state(True, True).lead_detected)
    self.assertFalse(plan.hasLead)
    sm.valid['longitudinalPlan'] = False
    self.assertFalse(self.state(True, True).lead_detected)
    sm.valid['longitudinalPlan'] = True
    plan.longitudinalPlanSource = 'cruise'
    self.assertFalse(self.state(True, True).lead_detected)

  def test_end_to_end_border_changes_when_slowing(self):
    # These manual ExperimentalMode projections use the explicitly selected stock family.
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.STOCK))), block=True)
    self.ui.sm['selfdriveState'].experimentalMode = True
    combined = self.state(True, True)
    self.assertEqual(rgba(axis_status_color(combined)), (22, 127, 64, 255))
    self.ui.sm.put('longitudinalPlan', NS(aTarget=-0.5, hasLead=True, shouldStop=False, longitudinalPlanSource='lead0'))
    slowing = self.state(True, True)
    self.assertEqual(slowing.e2e_slowdown, 'Lead vehicle')
    self.assertEqual(driving_mode_description(slowing), 'Slowing Down')
    from openpilot.starpilot.ui.onroad_cem_gauge import IndicatorType, gauge_data
    gauge = gauge_data(slowing)
    assert gauge is not None
    self.assertEqual(gauge.indicator_type, IndicatorType.LEAD)
    self.assertEqual(rgba(axis_status_color(slowing)), (218, 111, 37, 255))
    self.assertEqual(rgba(axis_status_color(replace(combined, longitudinal_active=False))), (10, 186, 181, 255))
    self.assertEqual(rgba(axis_status_color(replace(combined, lateral_active=False))), (255, 105, 180, 255))
    self.assertEqual(rgba(axis_status_color(replace(combined, lateral_active=False, longitudinal_active=False))), (18, 40, 57, 255))

  def test_end_to_end_cruise_reduction_does_not_color_the_border(self):
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.STOCK))), block=True)
    self.ui.sm['selfdriveState'].experimentalMode = True
    car = self.ui.sm['carState']
    self.ui.sm['slcState'].hasCeiling = False
    car.vEgo, car.vCruise = 31.0, 97.0
    plan = NS(aTarget=-0.6, hasLead=False, shouldStop=False, longitudinalPlanSource='cruise')
    self.ui.sm.put('longitudinalPlan', plan)
    self.assertEqual(rgba(axis_status_color(self.state(True, True))), (22, 127, 64, 255))
    plan.longitudinalPlanSource = 'e2e'
    self.assertEqual(rgba(axis_status_color(self.state(True, True))), (218, 111, 37, 255))
    plan.longitudinalPlanSource = 'cruise'
    plan.shouldStop = True
    self.assertEqual(self.state(True, True).e2e_slowdown, 'Stopping')
    plan.shouldStop = False
    car.vEgo = 19.0
    self.assertEqual(self.state(True, True).e2e_slowdown, 'Slowing')
    self.ui.sm['deviceState'].startedMonoTime = NOW - 2_000_000_000
    plan.modelMonoTime = NOW - 10_000_000
    companion = NS(version=1, driveStartMonoTime=NOW - 2_000_000_000, forceStopEpisodeMonoTime=NOW - 20_000_000,
                   forceStopBraking=False, forceStopHolding=False, modelMonoTime=plan.modelMonoTime, sourcePlanMonoTime=NOW)
    self.ui.sm.put('starpilotLongitudinalPlan', companion)
    self.assertEqual(self.state(True, True).e2e_slowdown, 'Stopping')
    companion.sourcePlanMonoTime -= 1
    self.assertEqual(self.state(True, True).e2e_slowdown, 'Slowing')

  def test_end_to_end_pedal_override_keeps_lead_cue_between_model_and_plan(self):
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.STOCK))), block=True)
    sm = self.ui.sm
    sm['selfdriveState'].experimentalMode = True
    sm['selfdriveState'].state = 'overriding'
    sm['carState'].gasPressed = True
    action = NS(shouldStop=False, desiredAcceleration=-0.3)
    plan = NS(aTarget=-0.5, hasLead=True, shouldStop=False, longitudinalPlanSource='lead0', modelMonoTime=NOW - 50_000_000)
    sm.put('modelV2', NS(action=action))
    sm.put('longitudinalPlan', plan)
    sidebar = MiciSidebarWidgets(Mock())

    for age, expected in ((24_000_000, 'lead'), (101_000_000, 'slowdown')):
      sm.logMonoTime['longitudinalPlan'] = NOW - age
      state = self.state(True, False)
      self.assertTrue(state.longitudinal_overridden)
      self.assertFalse(state.longitudinal_active)
      self.assertIsNone(state.e2e_slowdown)
      self.assertEqual(sidebar._cue_name(state), expected)

    sm.logMonoTime['longitudinalPlan'] = NOW - 24_000_000
    action.shouldStop = True
    self.assertEqual(sidebar._cue_name(self.state(True, False)), 'stop')
    action.shouldStop = False
    plan.longitudinalPlanSource = 'e2e'
    self.assertEqual(sidebar._cue_name(self.state(True, False)), 'slowdown')
    plan.longitudinalPlanSource = 'lead0'
    sm['carState'].gasPressed = False
    self.assertEqual(sidebar._cue_name(self.state(True, False)), 'slowdown')

  def test_end_to_end_sidebar_previews_slowdown_without_longitudinal_engagement(self):
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.STOCK))), block=True)
    sm = self.ui.sm
    sm['selfdriveState'].experimentalMode = True
    sm['selfdriveState'].enabled = False
    sidebar = MiciSidebarWidgets(Mock())
    center = rl.Rectangle(476, 80, 60, 80)
    for stop, target, source, plan_stamp, expected in (
      (True, -0.12, 'cruise', NOW, '_stop_icon'),
      (False, -0.25, 'e2e', NOW, '_slowdown_icon'),
      (False, -0.12, 'lead0', NOW, '_lead_icon'),
      (False, -0.12, 'lead0', NOW - 1, '_gibbous_icon'),
      (False, -0.12, 'cruise', NOW, '_gibbous_icon'),
    ):
      with self.subTest(stop=stop, target=target, source=source, plan_stamp=plan_stamp):
        sm.put('modelV2', NS(action=NS(shouldStop=stop, desiredAcceleration=target)))
        sm.put('longitudinalPlan', NS(aTarget=-0.8, hasLead=source == 'lead0', shouldStop=False,
                                      longitudinalPlanSource=source, modelMonoTime=plan_stamp))
        for lateral in (True, False):
          state = self.state(lateral, False)
          self.assertFalse(state.longitudinal_active)
          self.assertIsNone(state.e2e_slowdown)
          self.assertEqual(rgba(axis_status_color(state)), (10, 186, 181, 255) if lateral else (18, 40, 57, 255))
          with patch.multiple(sidebar, **{name: Mock() for name in ('_stop_icon', '_slowdown_icon', '_lead_icon',
                                                                    '_curve_icon', '_gibbous_icon', '_chill_icon', '_speed_icon')}):
            sidebar._conditional(center, state)
            getattr(sidebar, expected).assert_called_once_with(center)
            sidebar._speed_icon.assert_not_called()
            if expected == '_slowdown_icon':
              sidebar._conditional(center, replace(state, alert=OnroadAlert(size=AlertSize.FULL)))
              sidebar._slowdown_icon.assert_called_once_with(center)
    sm.put('modelV2', NS(action=NS(shouldStop=True, desiredAcceleration=-0.5)))
    sm.valid['modelV2'] = False
    self.assertIsNone(self.state(True, False).e2e_preview_slowdown)
    sm.valid['modelV2'] = True
    sm['selfdriveState'].experimentalMode = False
    self.assertIsNone(self.state(True, False).e2e_preview_slowdown)

  def test_disengaged_lead_preview_rejects_spikes_and_bridges_interleaved_frames(self):
    sm = self.ui.sm
    sm['selfdriveState'].experimentalMode = True
    sm['selfdriveState'].enabled = False
    sm['carControl'].latActive = sm['carControl'].longActive = False
    sidebar = MiciSidebarWidgets(Mock())

    def cue(ms, plan_ms, target=-0.2, stop=False):
      now = NOW + ms * 1_000_000
      stamp = NOW + plan_ms * 1_000_000
      sm.put('modelV2', NS(action=NS(shouldStop=stop, desiredAcceleration=0.2)))
      sm.put('longitudinalPlan', NS(aTarget=target, hasLead=True, shouldStop=False,
                                   longitudinalPlanSource='lead0', modelMonoTime=stamp))
      for service in sm.logMonoTime:
        sm.logMonoTime[service] = stamp if service == 'longitudinalPlan' else now
        sm.recv_time[service] = sm.logMonoTime[service] / 1e9
      return sidebar._cue_name(self.adapter.build(ShellMode.ONROAD, now_ns=now).onroad)

    self.assertEqual(cue(0, 0), 'gibbous')
    self.assertEqual(cue(25, 0), 'gibbous')
    self.assertEqual(cue(50, 50, target=0.1), 'gibbous')
    self.assertEqual(cue(100, 100), 'gibbous')
    self.assertEqual(cue(150, 150), 'lead')
    self.assertEqual(cue(200, 150), 'lead')
    self.assertEqual(cue(215, 200), 'lead')
    self.assertEqual(cue(250, 250), 'lead')
    self.assertEqual(cue(300, 300, target=0.1), 'gibbous')
    self.assertEqual(cue(350, 350), 'gibbous')
    self.assertEqual(cue(400, 400), 'lead')
    self.assertEqual(cue(450, 400, stop=True), 'stop')
    self.assertEqual(cue(500, 450), 'gibbous')
    self.assertEqual(cue(550, 550), 'lead')
    self.assertEqual(cue(660, 550), 'gibbous')

  def test_aol_lead_preview_bridges_plan_gaps_without_renewing_on_generic_slowdown(self):
    sm = self.ui.sm
    sm['selfdriveState'].experimentalMode = True
    sm['selfdriveState'].enabled = False
    sm['carControl'].latActive = True
    sidebar = MiciSidebarWidgets(Mock())

    def cue(ms, source, lag=0, stop=False, stale=False):
      now = NOW + ms * 1_000_000
      sm.put('modelV2', NS(action=NS(shouldStop=stop, desiredAcceleration=-0.4)))
      sm.put('longitudinalPlan', NS(aTarget=-0.5, hasLead=source == 'lead0', shouldStop=False,
                                   longitudinalPlanSource=source, modelMonoTime=now - lag * 1_000_000))
      for service in sm.logMonoTime:
        sm.logMonoTime[service] = now
        sm.recv_time[service] = now / 1e9
      if stale:
        sm.logMonoTime["longitudinalPlan"] -= 101_000_000
      return sidebar._cue_name(self.adapter.build(ShellMode.ONROAD, now_ns=now).onroad)

    self.assertEqual(cue(0, 'lead0', 50), 'slowdown')
    self.assertEqual(cue(20, 'lead0'), 'lead')
    self.assertEqual(cue(70, 'lead0', 50), 'lead')
    self.assertEqual(cue(120, 'e2e'), 'lead')
    self.assertEqual(cue(270, 'e2e'), 'slowdown')
    self.assertEqual(cue(300, 'lead0'), 'lead')
    self.assertEqual(cue(310, 'lead0', stop=True), 'stop')
    self.assertEqual(cue(320, 'e2e'), 'slowdown')
    self.assertEqual(cue(330, 'lead0'), 'lead')
    self.assertEqual(cue(440, 'e2e', stale=True), 'slowdown')
    self.assertEqual(cue(450, 'e2e'), 'slowdown')

  def test_end_to_end_sidebar_previews_curve_candidate_in_aol(self):
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.STOCK))), block=True)
    sm = self.ui.sm
    sm['selfdriveState'].experimentalMode = True
    sm['selfdriveState'].enabled = False
    sm['carState'].vEgoCluster = 28.0
    sm['carState'].vCruiseCluster = 90.0
    action = NS(shouldStop=False, desiredAcceleration=0.0)
    sm.put('modelV2', NS(action=action))
    curve = NS(version=1, sessionId="preview", sequence=1, observedMonoTime=NOW,
               validUntilMonoTime=NOW + 100_000_000, modelMonoTime=NOW, configured=True,
               documentValid=True, hasCandidate=True, candidateMps=18.0, hasCeiling=False,
               applied=False, controlling=False, training=False, calibrationProgress=0.0,
               comfortAccel=2.0, bindingDistance=30.0, reason="not_eligible",
               plannerStatus="not_selected", persistenceStatus="saved", glow=False, curveOnly=True,
               hasRoadCurvature=True, roadCurvature=0.01)
    sm['slcState'].curve = curve
    sidebar = MiciSidebarWidgets(Mock())
    state = self.state(True, False)
    self.assertEqual(state.e2e_preview_slowdown, 'Curve')
    self.assertEqual(sidebar._cue_name(state), 'curve')
    self.assertIsNone(state.e2e_slowdown)
    self.assertFalse(state.longitudinal_active)
    self.assertEqual(rgba(axis_status_color(state)), (10, 186, 181, 255))
    self.assertIsNone(onroad.active_curve_curvature(state))

    action.shouldStop = True
    self.assertEqual(self.state(True, False).e2e_preview_slowdown, 'Stopping')
    action.shouldStop = False
    curve.candidateMps = 25.0
    self.assertIsNone(self.state(True, False).e2e_preview_slowdown)
    curve.candidateMps = 18.0
    curve.validUntilMonoTime = NOW - 1
    self.assertIsNone(self.state(True, False).e2e_preview_slowdown)

  def test_manual_curve_before_first_engagement(self):
    sm = self.ui.sm
    sm['selfdriveState'].enabled = sm['selfdriveState'].experimentalMode = False
    sm['carState'].vCruiseCluster = 255
    model = NS(action=NS(shouldStop=False, desiredAcceleration=0.0),
               orientationRate=NS(z=[0.12] * 33, t=[i / 5 for i in range(33)]),
               velocity=NS(x=[15.0] * 33))
    sm.put('modelV2', model)
    state = self.state(False, False)
    self.assertFalse(state.engaged or state.longitudinal_active or state.lateral_active)
    self.assertEqual(MiciSidebarWidgets(Mock())._cue_name(state), 'curve')
    self.assertEqual(rgba(axis_status_color(state)), (18, 40, 57, 255))
    self.assertIsNone(onroad.active_curve_curvature(state))
    sm['carState'].leftBlinker = True
    self.assertIsNone(self.state(False, False).e2e_preview_slowdown)
    sm['carState'].leftBlinker = False
    sm.valid['modelV2'] = False
    self.assertIsNone(self.state(False, False).e2e_preview_slowdown)
    sm.valid['modelV2'] = True
    sm.logMonoTime['modelV2'] = NOW - 1
    model.orientationRate.z = [0.0] * 33
    self.assertIsNone(self.state(False, False).e2e_preview_slowdown)

  def test_generic_slowdown_requires_continuous_deceleration(self):
    show = self.adapter._show_generic_slowdown
    for ms in range(0, 1000, 50):
      self.assertEqual(show(-.35, NOW + ms * 1_000_000), ms >= 750)
    self.assertFalse(show(-.2, NOW + 1_000_000_000))
    self.assertTrue(show(-.5, NOW + 1_050_000_000))
    self.assertFalse(show(-.35, NOW + 2_000_000_000))

  def test_boost_rejects_brief_requests_and_accepts_sustained_requests(self):
    from openpilot.starpilot.ui.onroad_conditional import BoostDisplay

    boost = BoostDisplay()
    for ms in range(0, 2000, 50):
      self.assertFalse(boost.update(ms * 1_000_000, .16 if ms % 700 < 500 else .08))
    for ms in range(2000, 3500, 50):
      self.assertEqual(boost.update(ms * 1_000_000, .16), ms >= 3250)
    self.assertFalse(boost.update(3_500_000_000, 0.))

  def test_extra_boost_needs_matching_current_plan_and_yields_to_slowdown(self):
    from openpilot.starpilot.ui.onroad_cem_gauge import gauge_data

    sm = self.ui.sm
    sm['deviceState'].startedMonoTime = NOW - 1_000_000_000
    sm['selfdriveState'].experimentalMode = True
    plan = NS(aTarget=.4, hasLead=False, shouldStop=False, longitudinalPlanSource='e2e', modelMonoTime=NOW - 10_000_000)
    sm.put('longitudinalPlan', plan)
    receipt = NS(version=1, driveStartMonoTime=sm['deviceState'].startedMonoTime, modelMonoTime=plan.modelMonoTime,
                 sourcePlanMonoTime=NOW, extraBoostMps2=.2, forceStopBraking=False, forceStopHolding=False)
    sm.put('starpilotLongitudinalPlan', receipt)
    state = self.state(True, True)
    self.assertTrue(state.extra_boost_active)
    self.assertEqual(rgba(axis_status_color(state)), rgba(axis_status_color(replace(state, extra_boost_active=False))))
    self.assertEqual(driving_mode_description(state), "Boosting")
    gauge = gauge_data(state)
    assert gauge is not None
    self.assertEqual(gauge.text, 'BOOST')
    sidebar = MiciSidebarWidgets(Mock())
    self.assertEqual(sidebar._cue_name(state), 'boost')
    self.assertNotEqual(sidebar._cue_name(replace(state, alert=OnroadAlert(size=AlertSize.FULL))), 'boost')
    self.assertIsNone(gauge_data(replace(state, alert=OnroadAlert(size=AlertSize.FULL))))
    self.assertFalse(self.state(True, False).extra_boost_active)
    receipt.modelMonoTime -= 1
    self.assertFalse(self.state(True, True).extra_boost_active)
    receipt.modelMonoTime = plan.modelMonoTime
    plan.shouldStop = True
    self.assertFalse(self.state(True, True).extra_boost_active)

  def test_replay_with_no_saved_mode_uses_the_recorded_experimental_state(self):
    from openpilot.tools.replay.display_clock import ClockSample

    self.ui.sm['selfdriveState'].experimentalMode = True
    sidebar = MiciSidebarWidgets(Mock())
    self.assertEqual(sidebar._cue_name(self.state(True, True)), 'gibbous')
    self.ui.replay_clock = object()
    self.ui.replay_sample = self.ui.sm.replay_sample = ClockSample(NOW, None, NOW, epoch=1, valid=True)
    self.assertEqual(sidebar._cue_name(self.state(True, True)), 'gibbous')
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.CEM))), block=True)
    self.adapter._conditional_read_ns = None
    self.assertEqual(sidebar._cue_name(self.state(True, True)), 'chill')

  def test_selected_e2e_keeps_gibbous_in_reverse(self):
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.STOCK))), block=True)
    self.ui.params.put_bool('ExperimentalMode', True, block=True)
    self.ui.sm['carState'].gearShifter = 'reverse'
    self.ui.sm['selfdriveState'].experimentalMode = False
    sidebar = MiciSidebarWidgets(Mock())
    state = self.state(False, False)
    for size in (AlertSize.NONE, AlertSize.FULL):
      self.assertEqual(sidebar._cue_name(replace(state, alert=OnroadAlert(size=size))), 'gibbous')
    self.assertEqual(sidebar._cue_name(replace(state, e2e_slowdown='Stopping')), 'stop')
    self.assertEqual(sidebar._cue_name(replace(state, conditional_configured=ModeChoice.CEM)), 'chill')
    self.assertEqual(sidebar._cue_name(replace(state, e2e_selected=False)), 'chill')

  def test_saved_mode_owns_the_resting_moon_when_live_mode_disagrees(self):
    sidebar = MiciSidebarWidgets(Mock())
    for choice, baseline, expected in ((ModeChoice.STOCK, True, 'gibbous'),
                                       (ModeChoice.STOCK, False, 'chill'),
                                       (ModeChoice.CEM, True, 'chill')):
      self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=choice))), block=True)
      self.ui.params.put_bool('ExperimentalMode', baseline, block=True)
      self.adapter._conditional_read_ns = None
      for gear in ('drive', 'reverse'):
        self.ui.sm['carState'].gearShifter = gear
        for live in (False, True):
          self.ui.sm['selfdriveState'].experimentalMode = live
          self.assertEqual(sidebar._cue_name(self.state(False, False)), expected, (choice, baseline, gear, live))

  def test_end_to_end_sidebar_uses_the_active_slowdown_reason(self):
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.STOCK))), block=True)
    self.ui.sm['selfdriveState'].experimentalMode = True
    self.ui.sm['carState'].vEgo, self.ui.sm['carState'].vCruise = 31.0, 97.0
    self.ui.sm['slcState'].hasCeiling = False
    sidebar = MiciSidebarWidgets(Mock())
    center = rl.Rectangle(476, 80, 60, 80)
    for source, accel, stop, expected in (
      ('cruise', 0.0, False, '_gibbous_icon'),
      ('cruise', -1.0, False, '_gibbous_icon'),
      ('e2e', -0.24, False, '_gibbous_icon'),
      ('e2e', -0.5, False, '_slowdown_icon'),
      ('e2e', -0.9, True, '_stop_icon'),
      ('lead0', -0.5, False, '_lead_icon'),
    ):
      with self.subTest(source=source, accel=accel, stop=stop):
        self.ui.sm.put('longitudinalPlan', NS(aTarget=accel, hasLead=source == 'lead0', shouldStop=stop,
                                              longitudinalPlanSource=source))
        icons = {name: Mock() for name in ('_chill_icon', '_gibbous_icon', '_slowdown_icon', '_stop_icon',
                                           '_lead_icon', '_curve_icon', '_speed_icon', '_active_icon')}
        with patch.multiple(sidebar, **icons):
          state = self.state(True, True)
          sidebar._conditional(center, state)
          icons[expected].assert_called_once_with(center)
          for name, icon in icons.items():
            if name != expected:
              icon.assert_not_called()
          if expected == '_slowdown_icon':
            self.assertEqual(state.e2e_slowdown, 'Slowing')
            self.assertEqual(rgba(axis_status_color(state)), (218, 111, 37, 255))
            sidebar._conditional(center, replace(state, alert=OnroadAlert(size=AlertSize.FULL)))
            icons['_gibbous_icon'].assert_called_once_with(center)
            icons['_chill_icon'].assert_not_called()
            icons[expected].assert_called_once()

  def test_both_profile_compositions_use_axis_border_and_fixtures_remain_combined(self):
    engaged_fixture = reference_onroad("onroad_engaged_no_camera")
    self.assertTrue(engaged_fixture.lateral_active and engaged_fixture.longitudinal_active)
    disengaged_fixture = reference_onroad("onroad_disengaged_no_camera")
    self.assertFalse(disengaged_fixture.lateral_active or disengaged_fixture.longitudinal_active)
    gray, blue = (145, 155, 149, 255), (18, 40, 57, 255)
    cases = [(False, False, False, OnroadAlert(), blue),
             (True, False, False, OnroadAlert(), (10, 186, 181, 255)),
             (False, True, False, OnroadAlert(), (255, 105, 180, 255)),
             (True, True, False, OnroadAlert(), (22, 127, 64, 255)),
             (True, False, False, OnroadAlert(size=AlertSize.SMALL), blue)]
    cases += [(True, longitudinal, True, alert, color) for longitudinal in (False, True) for alert, color in (
      (OnroadAlert(), gray), (OnroadAlert(size=AlertSize.SMALL), gray), (OnroadAlert(size=AlertSize.MID), gray),
      (OnroadAlert(size=AlertSize.FULL), blue), (OnroadAlert(size=AlertSize.SMALL, critical=True), blue))]
    cases = [(*case, None) for case in cases]
    cases += [(False, False, False, alert, color, True) for alert, color in (
      (OnroadAlert(), (18, 40, 57, 255)),
      (OnroadAlert(size=AlertSize.SMALL, text1='Steering Paused'), (18, 40, 57, 255)),
      (OnroadAlert(size=AlertSize.MID), (18, 40, 57, 255)),
      (OnroadAlert(size=AlertSize.FULL), blue), (OnroadAlert(size=AlertSize.SMALL, critical=True), blue))]
    cases.append((True, False, False, OnroadAlert(), (18, 40, 57, 255), False))
    cases = [(*case, False) for case in cases]
    cases += [(True, True, override, alert, color, None, True) for override, alert, color in (
      (False, OnroadAlert(), (201, 34, 49, 255)),
      (False, OnroadAlert(size=AlertSize.SMALL, critical=True), blue),
      (False, OnroadAlert(), (201, 34, 49, 255)),
      (True, OnroadAlert(), gray),
      (False, OnroadAlert(size=AlertSize.FULL), blue),
      (False, OnroadAlert(), (201, 34, 49, 255)))]
    for lateral, longitudinal, override, alert, compact_color, latched, traffic in cases:
      state = replace(self.state(lateral, longitudinal), driver_override_active=override, alert=alert,
                      aol_latched=latched, traffic_mode=traffic)
      for layout in state.customization['layouts'].values():
        layout[MODE_WIDGET]['enabled'] = True
      for profile in (Profile.LARGE, Profile.COMPACT):
        with self.subTest(profile=profile, lateral=lateral, longitudinal=longitudinal, override=override, alert=alert):
          view = onroad.OnroadView.__new__(onroad.OnroadView)
          view.personality = Mock()
          object.__setattr__(view, "fonts", NS(profile=profile, draw=Mock(), measure=Mock(return_value=NS(width=100, height=30)),
                                              vertical_ink=Mock(return_value=(0, 20)), horizontal_ink=Mock(return_value=(0, 100))))
          view.camera_layer = Mock()
          view.extra_overlays = None
          view.alert = Mock()
          view.torque_bar = Mock()
          view.unified_speed = Mock()
          view.navigation = Mock()
          view.navigation_favorites = Mock()
          view.background_layer = None
          view.projection_viewport = None
          view._corner_cache = Mock()
          # Operation Redshift stretches the existing fade over the new camera rectangle.
          view._fade = Mock(width=476, height=240)
          view.current_speed = Mock()
          view.steering_wheel = Mock()
          view.compact_hud = Mock()
          view.compact_sidebar = Mock()
          with patch.object(onroad.clip, "begin_scissor_mode"), patch.object(onroad.clip, "end_scissor_mode"), \
               patch.object(onroad.rl, "draw_rectangle_rec"), patch.object(onroad.rl, "draw_rectangle_gradient_v"), \
               patch.object(onroad.rl, "draw_rectangle_lines_ex"), patch.object(onroad.rl, "draw_rectangle"), \
               patch.object(onroad.rl, "draw_texture_pro"), patch.object(onroad.StatusEdge, "draw") as border, \
               patch.object(onroad, "render_corner_hint"), patch.object(onroad, "draw_top_scrim") as top_scrim, \
               patch.object(onroad.horizon, "draw_art") as horizon_art, \
               patch.object(view, "_slc_actions"):
            view.render(state)
            stock_width = 30 if profile == Profile.LARGE else 6
            self.assertEqual(border.call_args.args[2], stock_width)
            view.render(replace(state, customization={**state.customization, "borderWidth": 50},
                                camera_available=True, horizon_layout=profile == Profile.LARGE))
            self.assertEqual(border.call_args.args[2], 15 if profile == Profile.LARGE else 4)
            if profile == Profile.LARGE:
              road = view.camera_layer.call_args.args[0]
              shade = top_scrim.call_args.args[0]
              feather = next(call.args[1] for call in horizon_art.call_args_list if call.args[0] == 'bottom-feather.png')
              self.assertEqual((road.x, road.y), (15, 15))
              self.assertEqual((shade.x, shade.y, shade.width, shade.height), (road.x, road.y, road.width, road.height))
              self.assertEqual((feather.x, feather.width), (road.x, road.width))
              self.assertAlmostEqual(feather.y + feather.height, road.y + road.height, places=3)
              hud = view.alert.render.call_args.args[0]
              self.assertEqual((hud.x, hud.y), (30, 30))
          expected = compact_color
          self.assertEqual(rgba(border.call_args.args[3]), expected)
          if alert.size == AlertSize.NONE:
            drawn = [call.args[0] for call in view.fonts.draw.call_args_list]
            self.assertIn(driving_mode_description(state), drawn)
            if not longitudinal and (not lateral or latched is False) and not override:
              self.assertIn("Disengaged", drawn)

  def test_driving_mode_text_uses_active_axes_and_effective_mode(self):
    # These manual ExperimentalMode projections use the explicitly selected stock family.
    self.ui.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.STOCK))), block=True)
    from openpilot.starpilot.ui.conditional_status import ConditionalDisplay

    base = self.state(True, True)
    for changes, expected in [
      ({}, 'Cruising'),
      ({'experimental_enabled': True}, 'Cruising'),
      ({'longitudinal_active': False}, 'Always On Lateral'),
      ({'lateral_active': False}, 'Speed Control Only'),
      ({'switchback_mode': True, 'traffic_mode': True}, 'Switchback Mode'),
      ({'traffic_mode': True, 'experimental_enabled': True}, 'Traffic Mode'),
      ({'longitudinal_overridden': True}, 'ACC - Override'),
      ({'lateral_active': False, 'longitudinal_active': False, 'traffic_mode': True,
        'switchback_mode': True, 'experimental_enabled': True}, 'Disengaged'),
      ({'lateral_active': False, 'longitudinal_active': False, 'stock_cruise_active': True}, 'Stock ACC'),
      ({'longitudinal_active': False, 'stock_cruise_active': True}, 'Always On Lateral'),
    ]:
      with self.subTest(changes=changes):
        self.assertEqual(driving_mode_description(replace(base, **changes)), expected)
    stop = ConditionalDisplay(ModeChoice.CEM, True, 'cem_stop', 8, 'test', 1)
    chill = replace(stop, effective_experimental=False, reason='manual_chill')
    self.assertEqual(driving_mode_description(replace(base, conditional_effective=stop)), 'Slowing Down')
    self.assertEqual(driving_mode_description(replace(base, experimental_enabled=True, conditional_effective=chill)), 'Cruising')
    self.assertEqual(driving_mode_description(replace(base, traffic_mode=True, conditional_effective=stop)), 'Slowing Down')

  def test_mode_widget_is_optional_and_yields_to_alerts(self):
    from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert

    state = self.state(True, True)
    for profile in (Profile.LARGE, Profile.COMPACT):
      view = onroad.OnroadView.__new__(onroad.OnroadView)
      view.personality = Mock()
      self.enterContext(patch.object(view, 'fonts', NS(profile=profile, draw=Mock()), create=True))
      view._driving_mode(state)
      view.fonts.draw.assert_not_called()
      state.customization['layouts'][profile][MODE_WIDGET]['enabled'] = True
      for size in (AlertSize.SMALL, AlertSize.MID, AlertSize.FULL):
        view._driving_mode(replace(state, alert=OnroadAlert(size=size)))
        view.fonts.draw.assert_not_called()

  def test_factory_resume_max_after_cancel(self):
    from openpilot.starpilot.ui.unified_speed_presentation import resolve_unified_speed

    self.ui.CP.openpilotLongitudinalControl = False
    self.ui.CP.pcmCruise = True
    car = self.ui.sm["carState"]
    car.cruiseState = NS(enabled=False, available=True)
    car.gearShifter = 'drive'

    def shown():
      return resolve_unified_speed(replace(self.state(False, False), metric=False)).max_text

    car.vCruiseCluster = 255.
    self.assertEqual(shown(), '–')
    for mph in (22, 30):
      car.cruiseState.enabled = True
      car.vCruiseCluster = mph * 1.609344
      self.assertEqual(shown(), str(mph))
    car.cruiseState.enabled = False
    car.vCruiseCluster = 255.
    self.assertEqual(shown(), '30')
    state = self.state(False, False)
    self.assertFalse(state.cruise_active)
    self.assertIsNone(state.cruise_kph)
    self.assertEqual(resolve_unified_speed(replace(state, metric=True)).max_text, '48')
    self.ui.started_frame += 1
    self.assertEqual(shown(), '–')
    car.cruiseState.enabled = True
    car.vCruiseCluster = 40.
    self.state(False, False)
    car.cruiseState.enabled = car.cruiseState.available = False
    car.vCruiseCluster = 255.
    self.assertEqual(shown(), '–')
    car.cruiseState.available = True
    self.assertEqual(shown(), '–')

  def test_stock_cruise_is_distinct_from_system_long_and_lateral(self):
    self.ui.CP.openpilotLongitudinalControl = False
    self.ui.CP.pcmCruise = True
    self.ui.sm["carState"].cruiseState.enabled = True
    state = self.state(False, False)
    self.assertTrue(state.stock_cruise_active)
    self.assertTrue(state.cruise_active)
    self.assertFalse(state.longitudinal_active)
    self.assertEqual(rgba(axis_status_color(state)), (18, 40, 57, 255))
    fonts = Mock(profile=Profile.LARGE)
    fonts.measure.return_value = NS(width=20, height=10)
    fonts.vertical_ink.return_value = (0, 10)
    fonts.horizontal_ink.return_value = (0, 20)
    with patch("openpilot.starpilot.ui.onroad_large_widgets.draw_control_card"), patch.object(rl, "draw_line_ex"), \
         patch.object(rl, "draw_rectangle"), patch("openpilot.starpilot.ui.horizon.label") as hlabel:
      CurrentSpeedHud(fonts).render(rl.Rectangle(30, 30, 1800, 1020), state)
    self.assertEqual(rgba(hlabel.call_args_list[0].args[-1]), (255, 255, 255, 255))
    fonts.profile = Profile.COMPACT
    compact = CompactHudRenderer(fonts, Path("/unused"))
    with patch("openpilot.starpilot.ui.onroad_compact_widgets.rl.draw_circle_gradient"):
      compact.render(state)
      compact.render(replace(state, observed_ns=state.observed_ns + 20_000_000))
    self.assertGreater(compact._set_speed_alpha.x, 0)
    self.assertEqual(compact._wheel_alpha.x, 0)
    self.ui.sm["carState"].canValid = False
    invalid = self.state(False, False)
    self.assertFalse(invalid.cruise_active)
    self.assertIsNone(invalid.cruise_kph)

  def test_lost_control_clears_steering_and_cruise_immediately_and_cancels_touch(self):
    self.ui.sm.put("controlsState", NS(longControlState="pid", lateralControlState=NS(which=lambda: "torqueState")))
    self.ui.sm.put("carOutput", NS(actuatorsOutput=NS(torque=0.4)))
    active = self.state(True, True)
    self.assertTrue(active.torque_source_available)
    self.assertAlmostEqual(active.torque_utilization, -0.4)
    requests = []
    touch = OnroadInput(requests.append, Profile.LARGE)
    touch.press(120, 530, active)
    self.ui.sm.logMonoTime["carControl"] = NOW - 300_000_000
    stale = self.adapter.build(ShellMode.ONROAD, now_ns=NOW).onroad
    self.assertFalse(stale.lateral_active or stale.longitudinal_active or stale.cruise_active)
    self.assertEqual(rgba(axis_status_color(stale)), (18, 40, 57, 255))
    touch.release(120, 530, stale)
    self.assertEqual(requests, [])
    fonts = Mock(profile=Profile.COMPACT)
    fonts.measure.return_value = NS(width=20, height=10)
    fonts.vertical_ink.return_value = (0, 10)
    compact = CompactHudRenderer(fonts, Path("/unused"))
    fonts.horizontal_ink.return_value = (0, 20)
    compact._wheel = rl.Texture()
    with patch.object(compact, "prepare"), patch("openpilot.starpilot.ui.onroad_compact_widgets.rl.draw_texture_pro"), \
         patch("openpilot.starpilot.ui.onroad_compact_widgets.rl.draw_circle_gradient"):
      compact.render(active)
      compact.render(replace(active, observed_ns=active.observed_ns + 20_000_000))
      self.assertGreater(compact._wheel_alpha.x, 0)
      self.assertGreater(compact._set_speed_alpha.x, 0)
      compact.render(replace(stale, observed_ns=active.observed_ns + 40_000_000))
    self.assertEqual(compact._wheel_alpha.x, 0)
    assert compact._last_cruise_ns is not None
    self.assertEqual(compact._set_speed_opacity(stale, compact._last_cruise_ns + 1), 0)
    self.assertEqual(compact._set_speed_opacity(stale, compact._last_cruise_ns + 150_000_001), 0)
    self.assertEqual(compact._set_speed_alpha.x, 0)
    torque = TorqueBarWidget()
    with record_gpu() as gpu, patch('openpilot.starpilot.ui.onroad_torque.time.monotonic', return_value=1.0) as clock:
      torque.render(rl.Rectangle(0, 0, 476, 240), active, 536)
      self.assertGreater(torque._alpha_filter.x, 0)
      gpu.frames.clear()
      clock.return_value = 1.49
      torque.render(rl.Rectangle(0, 0, 476, 240), stale, 536)
      self.assertTrue(gpu.frames)
      gpu.frames.clear()
      clock.return_value = 1.51
      torque.render(rl.Rectangle(0, 0, 476, 240), stale, 536)
      self.assertFalse(gpu.frames)
    self.assertEqual(torque._alpha_filter.x, 0)

  def test_banked_demand_reaches_actual_widget_and_resets_on_feedback_kind_change(self):
    self.ui.CP.maxLateralAccel = 1.5
    self.ui.sm["carState"].vEgo = 20
    self.ui.sm.put("vehicleParameters", NS(valid=True, roll=.08))
    self.ui.sm.put("controlsState", NS(longControlState="pid", lateralControlState=NS(which=lambda: "curvatureState"),
                                        curvature=.001, desiredCurvature=.001))
    state = self.state(True, False)
    self.assertTrue(state.torque_is_demand and state.torque_source_available)
    self.assertAlmostEqual(state.torque_utilization, .4 / 1.5)
    widget = TorqueBarWidget()
    rect = rl.Rectangle(0, 0, 476, 240)
    with record_gpu() as gpu:
      for _ in range(30):
        widget.render(rect, state, 536)
      self.assertGreater(gpu.frames[-1].uniforms['indicatorNormals'][2], 0)
      self.assertEqual(gpu.frames[-1].uniforms['gradient'][1:], (1, 0, 1))
      widget.render(rect, replace(state, torque_is_demand=False, torque_utilization=-1), 536)
      self.assertLess(widget._torque_filter.x, 0, "never color retained demand as actual torque")
      widget.render(rect, replace(state, torque_drive_frame=99, torque_utilization=-1), 536)
      self.assertLess(widget._torque_filter.x, 0, "new drive resets prior direction")
      self.ui.sm.logMonoTime["vehicleParameters"] = NOW - 1_000_000_000
      stale = self.state(True, False)
      self.assertFalse(stale.torque_source_available)
      gpu.frames.clear()
      widget.render(rect, stale, 536)
      self.assertFalse(gpu.frames)
      self.assertEqual(widget._torque_filter.x, 0)

  def test_missing_actual_torque_output_stays_hidden_with_active_axes(self):
    self.ui.sm.put("controlsState", NS(longControlState="pid", lateralControlState=NS(which=lambda: "torqueState")))
    state = self.state(True, True)
    self.assertTrue(state.lateral_active)
    self.assertFalse(state.torque_source_available)
    torque = TorqueBarWidget()
    with record_gpu() as gpu:
      torque.render(rl.Rectangle(0, 0, 476, 240), state, 536)
    self.assertFalse(gpu.frames or gpu.loads)
    self.assertEqual(torque._alpha_filter.x, 0)

  def test_pressed_control_cancels_on_axis_transition_even_with_fresh_transport(self):
    active = self.state(True, True)
    requests = []
    touch = OnroadInput(requests.append, Profile.LARGE)
    touch.press(120, 530, active)
    touch.release(120, 530, self.state(True, False))
    self.assertEqual(requests, [])
    self.assertFalse(replace(active, lateral_active=False, longitudinal_active=False).cruise_active)

  def test_clock_text_supports_12_and_24_hour_formats(self):
    evening = datetime(2026, 10, 7, 18, 0)
    self.assertEqual(clock_text(evening), "6:00 PM")
    self.assertEqual(clock_text(evening, use_24_hour=True), "18:00")

    midnight = datetime(2026, 10, 8, 0, 0)
    self.assertEqual(clock_text(midnight), "12:00 AM")
    self.assertEqual(clock_text(midnight, use_24_hour=True), "00:00")



  def test_stock_acc_green_keeps_system_long_inactive_and_aol_cyan(self):
    from opendbc.car.subaru.interface import CarInterface
    from opendbc.car.subaru.values import CAR

    self.ui.CP = CarInterface.get_non_essential_params(CAR.SUBARU_CROSSTREK_2025)
    self.ui.sm['carState'].cruiseState.enabled = True
    state = self.state(True, False)
    self.assertTrue(state.stock_cruise_active)
    self.assertFalse(state.longitudinal_active)
    self.assertEqual(rgba(axis_status_color(state)), (22, 127, 64, 255))
    self.assertEqual(rgba(axis_status_color(replace(state, experimental_enabled=True))), (22, 127, 64, 255))
    self.ui.sm['carState'].gasPressed = True
    self.assertEqual(rgba(axis_status_color(self.state(True, False))), (145, 155, 149, 255))
    self.ui.sm['carState'].gasPressed = False
    self.ui.sm['carState'].cruiseState.enabled = False
    self.assertEqual(rgba(axis_status_color(self.state(True, False))), (10, 186, 181, 255))
    self.ui.sm['carState'].cruiseState.enabled = True
    self.ui.sm.logMonoTime['carState'] = NOW - 300_000_000
    self.assertFalse(self.state(True, False).stock_cruise_active)


if __name__ == "__main__":
  unittest.main()
