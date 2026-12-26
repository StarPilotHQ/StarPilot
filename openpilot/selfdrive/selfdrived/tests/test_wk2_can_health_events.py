"""WK2 alpha long CAN storm containment: alert, event and state semantics (needs msgq, like the other selfdrived tests)."""
import unittest
from types import SimpleNamespace

try:
  from openpilot.cereal import log
  from openpilot.selfdrive.selfdrived.events import EVENTS, ET, Events
  from openpilot.selfdrive.selfdrived.state import StateMachine
except (ImportError, OSError) as e:  # msgq / params libraries are not built on every host
  raise unittest.SkipTest(f"selfdrived stack not importable: {e}") from e

from opendbc.car.chrysler.can_health import CanHealth, CanSample, Wk2CanHealthWatchdog

EventName = log.OnroadEvent.EventName
State = log.SelfdriveState.OpenpilotState
AlertStatus = log.SelfdriveState.AlertStatus


def sm(a_target=0.0, lead=None):
  lead = lead or SimpleNamespace(present=False, dRel=0.0, vRel=0.0)
  return {'radarState': SimpleNamespace(leadOne=lead), 'longitudinalPlan': SimpleNamespace(aTarget=a_target)}


def alert_for(event_type, *, v_ego=20.0, a_ego=0.0, a_target=0.0, lead=None, event=EventName.wk2CanLongYield):
  events = Events()
  events.add(event)
  cs = SimpleNamespace(vEgo=v_ego, aEgo=a_ego)
  alerts = events.create_alerts([event_type], [None, cs, sm(a_target, lead), True, 0, None])
  assert len(alerts) == 1
  return alerts[0]


class TestWk2CanHealthEvents(unittest.TestCase):
  def test_long_yield_is_long_only_and_persistent(self):
    rules = EVENTS[EventName.wk2CanLongYield]
    self.assertIn(ET.OVERRIDE_LONGITUDINAL, rules)
    self.assertIn(ET.PERMANENT, rules)
    for forbidden in (ET.SOFT_DISABLE, ET.IMMEDIATE_DISABLE, ET.USER_DISABLE, ET.NO_ENTRY, ET.OVERRIDE_LATERAL):
      self.assertNotIn(forbidden, rules)

  def test_bus_lost_is_immediate_disable_never_soft(self):
    rules = EVENTS[EventName.wk2CanBusLost]
    self.assertIn(ET.IMMEDIATE_DISABLE, rules)
    self.assertNotIn(ET.SOFT_DISABLE, rules)
    self.assertIn(ET.NO_ENTRY, rules)

  def test_alert_text_does_not_blame_the_cable(self):
    for event, event_type in ((EventName.wk2CanLongYield, ET.PERMANENT), (EventName.wk2CanBusLost, ET.PERMANENT)):
      text = alert_for(event_type, event=event).alert_text_1 + alert_for(event_type, event=event).alert_text_2
      self.assertNotIn("Faulty Cable", text)
      self.assertNotIn("Disconnected", text)

  def test_yield_alert_escalates_with_hard_braking_or_close_lead(self):
    calm = alert_for(ET.PERMANENT)
    self.assertEqual(calm.alert_status, AlertStatus.userPrompt)
    for kwargs in ({'a_target': -2.0}, {'a_ego': -2.0},
                   {'lead': SimpleNamespace(present=True, dRel=20.0, vRel=0.0)},
                   {'lead': SimpleNamespace(present=True, dRel=30.0, vRel=-10.0)}):
      urgent = alert_for(ET.PERMANENT, **kwargs)
      self.assertEqual(urgent.alert_status, AlertStatus.critical, kwargs)
      self.assertGreater(urgent.priority, calm.priority, kwargs)
    far = alert_for(ET.PERMANENT, lead=SimpleNamespace(present=True, dRel=80.0, vRel=-1.0))
    self.assertEqual(far.alert_status, AlertStatus.userPrompt)

  def test_tri_state_long_only_latch_keeps_the_system_enabled(self):
    machine = StateMachine()
    events = Events()
    events.add(EventName.pcmEnable)
    machine.update(events)
    events.clear()
    for _ in range(5):
      events.add(EventName.wk2CanLongYield)
      enabled, active = machine.update(events)
      overrides = [e.overrideLongitudinal for e in events.to_msg()]
      events.clear()
      self.assertTrue(enabled and active)
      self.assertTrue(any(overrides))  # controlsd: longActive = enabled and not any(overrideLongitudinal)
    self.assertEqual(machine.state, State.overriding)

  def test_tri_state_bus_lost_disables_immediately_without_countdown(self):
    machine = StateMachine()
    events = Events()
    events.add(EventName.pcmEnable)
    machine.update(events)
    events.clear()
    events.add(EventName.wk2CanLongYield)
    events.add(EventName.wk2CanBusLost)
    enabled, active = machine.update(events)
    self.assertFalse(enabled or active)
    self.assertEqual(machine.state, State.disabled)
    self.assertIn(ET.IMMEDIATE_DISABLE, machine.current_alert_types)
    self.assertNotIn(ET.SOFT_DISABLE, machine.current_alert_types)

  def test_re_engage_after_recovery_keeps_alpha_long_off(self):
    # The bus recovered (LONG_YIELD again): lateral may be re-enabled, longitudinal stays overridden.
    machine = StateMachine()
    events = Events()
    events.add(EventName.wk2CanLongYield)
    events.add(EventName.pcmEnable)
    machine.update(events)
    self.assertEqual(machine.state, State.overriding)

  def test_selfdrived_event_mapping(self):
    from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
    watchdog = Wk2CanHealthWatchdog()
    pandas = []
    this = SimpleNamespace(wk2_can_health=watchdog, sm={'pandaStates': pandas})
    cs = SimpleNamespace(canValid=True, canTimeout=False)

    def feed(sample, **cs_overrides):
      state = SimpleNamespace(transmitErrorCnt=sample.tec, errorPassive=sample.error_passive, busOff=sample.bus_off,
                              busOffCnt=sample.bus_off_cnt, canCoreResetCnt=sample.core_reset_cnt)
      pandas[:] = [SimpleNamespace(canState0=state)]
      return SelfdriveD.update_wk2_can_health(this, SimpleNamespace(**{**vars(cs), **cs_overrides}))  # ty: ignore[invalid-argument-type]  # test double

    self.assertEqual(feed(CanSample()), CanHealth.OK)
    self.assertEqual(feed(CanSample(tec=140, error_passive=True)), CanHealth.LONG_YIELD)
    self.assertEqual(feed(CanSample(tec=140, error_passive=True), canTimeout=True), CanHealth.BUS_LOST)
    self.assertEqual(feed(CanSample()), CanHealth.LONG_YIELD)
    missing = SimpleNamespace(sm={'pandaStates': pandas})
    self.assertEqual(SelfdriveD.update_wk2_can_health(missing, cs), CanHealth.OK)  # ty: ignore[invalid-argument-type]  # test double

  def test_card_latches_the_controller_yield_and_never_clears_it(self):
    from openpilot.selfdrive.car.card import Car
    watchdog = Wk2CanHealthWatchdog()
    pandas = []
    controller = SimpleNamespace(can_health_yield=False)
    this = SimpleNamespace(wk2_can_health=watchdog, sm={'pandaStates': pandas}, CI=SimpleNamespace(CC=controller))
    cs = SimpleNamespace(canValid=True, canTimeout=False)

    def feed(tec):
      state = SimpleNamespace(transmitErrorCnt=tec, errorPassive=False, busOff=False, busOffCnt=0, canCoreResetCnt=0)
      pandas[:] = [SimpleNamespace(canState0=state)]
      Car.update_wk2_can_health(this, cs)  # ty: ignore[invalid-argument-type]  # test double

    feed(0)
    self.assertFalse(controller.can_health_yield)
    feed(100)
    self.assertTrue(controller.can_health_yield)
    feed(0)
    self.assertTrue(controller.can_health_yield)
    # Other cars: no watchdog, nothing happens.
    other = SimpleNamespace(wk2_can_health=None, sm={'pandaStates': pandas}, CI=SimpleNamespace(CC=SimpleNamespace()))
    Car.update_wk2_can_health(other, cs)  # ty: ignore[invalid-argument-type]  # test double


if __name__ == "__main__":
  unittest.main()
