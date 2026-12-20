"""SLC source and lifecycle checks at the native longitudinal entry point."""

import json
import os
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import Mock, call, patch

from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR
from openpilot.starpilot.audio.departure_alert import DepartureNotifications
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.selfdrive.controls import plannerd
from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.starpilot.conditional_mode.preferences import SavedPreferences, encode_preferences
from openpilot.starpilot.conditional_mode.tests.test_projection import MONO
from openpilot.starpilot.speed_limits.runtime import Action as SlcAction, CruiseEvent as SlcCruiseEvent


class TestPlannerRuntimeLoop(unittest.TestCase):
  def test_slc_unit_change_preserves_cap_and_queued_driver_event(self):
    from openpilot.starpilot.speed_limits import offset_document as od
    from openpilot.starpilot.speed_limits.runtime import Action, CruiseEvent
    from openpilot.starpilot.speed_limits.tests import test_runtime_replay as replay
    fixture = replay.RuntimeReplayTests()
    fixture.setUp()
    sm, cp = fixture.sm, fixture.cp
    with tempfile.TemporaryDirectory() as directory:
      params = Params(directory)
      params.put_bool('SpeedLimitController', True, block=True)
      params.put('SLCConfirmation', 1, block=True)
      params.put('SLCPriority1', 'Dashboard', block=True)
      params.put('SLCOffsetSchedule', od.to_value(od.default_document(False)), block=True)
      owner = plannerd.SavedSlcLifecycle(params, cp, {})
      runtime, _ = owner.refresh(2_000_000_000)
      sm['carState'].vCruise = sm['carState'].vCruiseCluster = 60.
      sm.advance(2_900_000_000)
      pending = runtime.step(sm, cp, now_ns=2_900_000_000).message.slcState
      sm.advance(2_950_000_000)
      accepted = runtime.step(sm, cp, now_ns=2_950_000_000,
        request=Action(runtime.session_id, 1, pending.decisionId, pending.presentationId, 'accept'))
      self.assertEqual(accepted.result.ceiling.speed_mps, 25.)
      events = deque([CruiseEvent(1, 2_990_000_000, 60/3.6, 65/3.6, 'accel', 'card-producer', 2_990_000_000)])
      params.put_bool('IsMetric', True, block=True)
      metric, _ = owner.refresh(3_000_000_000, pending_cruise=events)
      self.assertIs(metric, runtime)
      self.assertEqual(len(events), 1)
      sm['carState'].vCruise = sm['carState'].vCruiseCluster = 65.
      sm.advance(3_000_000_000)
      output = metric.step(sm, cp, now_ns=3_000_000_000, cruise_event=events.popleft())
      self.assertEqual(output.result.ceiling.speed_mps, 25.)
      self.assertEqual(sm['carState'].vCruise, 65.)

  def test_slc_unit_changes_preserve_set_speed_and_driver_choices(self):
    from openpilot.common.constants import CV
    from openpilot.selfdrive.car.cruise import slc_target_kph
    from openpilot.starpilot.speed_limits import offset_document as od
    from openpilot.starpilot.speed_limits.runtime import Action, CruiseEvent
    from openpilot.starpilot.speed_limits.tests.test_runtime_replay import RuntimeReplayTests
    now = 2_000_000_000
    for confirmation, choice in ((False, 'applied'), (True, 'applied'), (False, 'ceiling'), (True, 'decline')):
      with self.subTest(confirmation=confirmation, choice=choice), tempfile.TemporaryDirectory() as directory:
        fixture = RuntimeReplayTests()
        fixture.setUp()
        sm, cp = fixture.sm, fixture.cp
        params = Params(directory)
        params.put_bool('SpeedLimitController', True, block=True)
        params.put('SLCConfirmation', int(confirmation), block=True)
        params.put('SLCPriority1', 'Dashboard', block=True)
        params.put('SLCOffsetSchedule', od.to_value(od.default_document(False)), block=True)
        owner = plannerd.SavedSlcLifecycle(params, cp, {})
        original, _ = owner.refresh(now)
        sm['slcDashboardObservation'].speedMps = 65 * CV.MPH_TO_MS
        baseline = slc_target_kph(65 * CV.MPH_TO_MS, False)
        sm['carState'].vCruise = sm['carState'].vCruiseCluster = baseline
        aligned = original.step(sm, cp, now_ns=now)
        self.assertTrue(aligned.message.slcState.hasAccepted)
        if choice == 'ceiling':
          selected = slc_target_kph(70 * CV.MPH_TO_MS, False)
          sm['carState'].vCruise = sm['carState'].vCruiseCluster = selected
          sm.advance(now + 50_000_000)
          chosen = original.step(sm, cp, now_ns=now + 50_000_000, cruise_event=CruiseEvent(
            1, now + 50_000_000, baseline / 3.6, selected / 3.6, 'accel', 'card-producer', now + 50_000_000))
          self.assertFalse(chosen.message.slcState.driverOverrideActive)
        elif choice == 'decline':
          sm['slcDashboardObservation'].speedMps = 55 * CV.MPH_TO_MS
          sm.advance(now + 50_000_000)
          pending = original.step(sm, cp, now_ns=now + 50_000_000).message.slcState
          sm.advance(now + 100_000_000)
          original.step(sm, cp, now_ns=now + 100_000_000,
            request=Action(original.session_id, 1, pending.decisionId, pending.presentationId, 'reject'))
        selected = float(sm['carState'].vCruise)
        params.put_bool('IsMetric', True, block=True)
        metric, changed = owner.refresh(now + 1_000_000_000)
        self.assertTrue(changed)
        sm.advance(now + 1_000_000_000)
        output = metric.step(sm, cp, now_ns=now + 1_000_000_000)
        self.assertFalse(output.message.slcState.hasPending)
        self.assertTrue(output.message.slcState.hasAccepted)
        self.assertEqual(sm['carState'].vCruise, selected)
        self.assertFalse(output.message.slcState.driverOverrideActive)
        if choice == 'decline':
          self.assertEqual(output.result.acceptance.basis, 'rejected')

  def test_slc_uses_current_set_units_and_retires_actions_when_units_change(self):
    cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
    with tempfile.TemporaryDirectory() as directory:
      params = Params(directory)
      params.put_bool('SpeedLimitController', True, block=True)
      params.put('SLCPriority1', 'Dashboard', block=True)
      owner = plannerd.SavedSlcLifecycle(params, cp, {})
      imperial, _ = owner.refresh(MONO)
      self.assertFalse(imperial.is_metric)
      actions, cruise = deque([object()]), deque([object()])
      params.put_bool('IsMetric', True, block=True)
      metric, changed = owner.refresh(MONO + 1_000_000_000, pending_actions=actions, pending_cruise=cruise)
      self.assertTrue(changed)
      self.assertTrue(metric.is_metric)
      self.assertIs(metric, imperial)
      self.assertFalse(actions)
      self.assertEqual(len(cruise), 1)

  def test_starpilot_loop_preserves_slc_transport_with_retired_mode_preferences(self):
    class EndLoop(Exception):
      pass

    cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
    with tempfile.TemporaryDirectory() as directory:
      params = Params(directory)
      params.put('CarParams', cp.to_bytes(), block=True)
      params.put_bool('SpeedLimitController', False, block=True)
      params.put_bool('ShowSpeedLimits', False, block=True)
      params.put_bool('CurveSpeedController', False, block=True)
      for enabled in (False, True):
        params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(
          mode=ModeChoice.CEM if enabled else ModeChoice.STOCK))), block=True)
        params.put_bool('SafeMode', not enabled, block=True)
        params.put_bool('UseStarPilotLongitudinalPlanner', enabled, block=True)
        with self.subTest(enabled=enabled):
          sm = Mock()
          sm.update.side_effect = EndLoop
          settings = {'CONDITIONAL_MODE_REPLAY_RUNTIME': '0',
                      'SLC_REPLAY_RUNTIME': '0', 'CURVE_REPLAY_RUNTIME': '0', 'LONG_PLANNER_REPLAY_RUNTIME': '0'}
          with patch.dict(os.environ, settings, clear=True), patch.object(plannerd, 'Params', return_value=params), \
               patch('openpilot.starpilot.audio.departure_alert.DepartureNotifications',
                     side_effect=lambda: DepartureNotifications(params)), \
               patch.object(plannerd, 'config_realtime_process'), \
               patch.object(messaging, 'PubMaster') as publisher, \
               patch.object(messaging, 'SubMaster', return_value=sm), patch.object(messaging, 'sub_sock') as subscribe:
            with self.assertRaises(EndLoop):
              plannerd.starpilot_main()
          self.assertEqual(subscribe.call_args_list, [
            call('carState', conflate=False),
            call('slcAction', conflate=False),
            call('slcCruiseEvent', conflate=False)])
          # Status and transport are reserved independently of saved SLC/CEM
          # admission, so a later saved change can attach without restarting.
          self.assertEqual(publisher.call_args.args[0], ['longitudinalPlan', 'starpilotLongitudinalPlan',
                                                       'driverAssistance', 'slcState'])

  def test_saved_slc_attaches_replaces_and_detaches_without_planner_restart(self):
    from openpilot.starpilot.longitudinal.tests.test_ioniq6_start import candidate
    from openpilot.starpilot.speed_limits.selection import Source
    _, cp = candidate(alternate=True)
    with tempfile.TemporaryDirectory() as directory:
      params = Params(directory)
      params.put_bool('ShowSpeedLimits', False, block=True)
      params.put_bool('SpeedLimitController', False, block=True)
      params.put('SLCPriority1', 'Dashboard', block=True)
      owner = plannerd.SavedSlcLifecycle(params, cp, {})
      self.assertTrue(plannerd.slc_transport_capable(cp, {}))
      self.assertEqual(owner.refresh(1_000_000_000), (None, True))
      params.put_bool('ShowSpeedLimits', True, block=True)
      display, changed = owner.refresh(2_000_000_000)
      self.assertTrue(changed)
      assert display is not None
      self.assertFalse(display.settings.enabled)
      self.assertFalse(display.vision_enabled)
      params.put('SLCPriority1', 'Vision', block=True)
      vision, changed = owner.refresh(3_000_000_000)
      self.assertTrue(changed)
      self.assertIsNot(vision, display)
      self.assertTrue(vision.vision_enabled)
      self.assertTrue(vision.vision_display_qualified)
      self.assertFalse(vision.vision_control_qualified)
      self.assertEqual(vision.settings.selection.slots[0], Source.VISION)
      session = vision.session_id
      pending_actions = deque([(3_000_000_000, SlcAction(session, 1, 1, 1, 'accept'))])
      pending_cruise = deque([SlcCruiseEvent(1, 3_000_000_000, 20., 21., 'set', session_id=session)])
      self.assertEqual(owner.refresh(3_050_000_000, pending_actions=pending_actions,
                                    pending_cruise=pending_cruise), (vision, False))
      self.assertEqual(len(pending_actions), 1)
      self.assertEqual(len(pending_cruise), 1)
      params.put_bool('SpeedLimitController', True, block=True)
      control, changed = owner.refresh(4_000_000_000, pending_actions=pending_actions, pending_cruise=pending_cruise)
      self.assertFalse(pending_actions)
      self.assertFalse(pending_cruise)
      self.assertTrue(changed)
      self.assertTrue(control.vision_control_qualified)
      self.assertFalse(control.vision_display_qualified)
      self.assertNotEqual(control.session_id, session)
      self.assertNotEqual(vision.session_id, session)  # Retired session was reset.
      params.put_bool('ShowSpeedLimits', False, block=True)
      params.put_bool('SpeedLimitController', False, block=True)
      pending_actions.append((4_050_000_000, SlcAction(control.session_id, 1, 1, 1, 'accept')))
      pending_cruise.append(SlcCruiseEvent(2, 4_050_000_000, 20., 21., 'set', session_id=control.session_id))
      self.assertEqual(owner.refresh(5_000_000_000, pending_actions=pending_actions,
                                    pending_cruise=pending_cruise), (None, True))
      self.assertFalse(pending_actions)
      self.assertFalse(pending_cruise)
      Path(params.get_param_path('ShowSpeedLimits')).write_bytes(b'invalid')
      self.assertEqual(owner.refresh(6_000_000_000), (None, True))
      self.assertEqual(Path(params.get_param_path('ShowSpeedLimits')).read_bytes(), b'invalid')
      passive = cp.as_builder() if hasattr(cp, 'as_builder') else cp.as_reader().as_builder()
      passive.passive = True
      params.put_bool('ShowSpeedLimits', True, block=True)
      self.assertFalse(plannerd.slc_transport_capable(passive, {}))
      self.assertIsNone(plannerd.SavedSlcLifecycle(params, passive, {}).refresh(7_000_000_000)[0])
      self.assertTrue(plannerd.slc_transport_capable(None, {'SLC_REPLAY_RUNTIME': '1'}))

  def test_optional_slc_sources_are_reserved_while_saved_runtime_is_absent(self):
    from openpilot.starpilot.longitudinal.tests.test_ioniq6_start import candidate
    _, cp = candidate(alternate=True)
    class EndLoop(Exception):
      pass
    with tempfile.TemporaryDirectory() as directory:
      params = Params(directory)
      params.put('CarParams', cp.to_bytes(), block=True)
      params.put_bool('ShowSpeedLimits', False, block=True)
      params.put_bool('SpeedLimitController', False, block=True)
      sm = Mock()
      sm.update.side_effect = EndLoop
      with patch.dict(os.environ, {}, clear=True), patch.object(plannerd, 'Params', return_value=params), \
           patch('openpilot.starpilot.audio.departure_alert.DepartureNotifications',
                     side_effect=lambda: DepartureNotifications(params)), \
           patch.object(plannerd, 'config_realtime_process'), \
           patch.object(messaging, 'PubMaster') as publisher, \
           patch.object(messaging, 'SubMaster', return_value=sm) as subscriber, patch.object(messaging, 'sub_sock'):
        with self.assertRaises(EndLoop):
          plannerd.starpilot_main()
      self.assertNotIn('slcCruiseCommand', publisher.call_args.args[0])
      for service in ('slcDashboardObservation', 'slcVisionObservation'):
        self.assertIn(service, subscriber.call_args.args[0])
        for check in ('ignore_alive', 'ignore_valid', 'ignore_avg_freq'):
          self.assertIn(service, subscriber.call_args.kwargs[check])
      for service in plannerd.NATIVE_PLAN_INPUTS:
        self.assertIn(service, subscriber.call_args.args[0])
        for check in ('ignore_alive', 'ignore_valid', 'ignore_avg_freq'):
          self.assertNotIn(service, subscriber.call_args.kwargs[check])
      self.assertIsNone(plannerd.SavedSlcLifecycle(params, cp, {}).refresh(1_000_000_000)[0])
