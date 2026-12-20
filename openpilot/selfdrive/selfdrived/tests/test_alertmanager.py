import random
from copy import copy
from types import SimpleNamespace
from typing import cast

from openpilot.cereal import log

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.selfdrived.events import Alert, EmptyAlert, EVENTS, ET, Events
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD


class TestAlertManager(OpenpilotTestCase):

  def test_duration(self):
    """
      Enforce that an alert lasts for max(alert duration, duration the alert is added)
    """
    for duration in range(1, 100):
      alert = None
      while not isinstance(alert, Alert):
        event = random.choice([e for e in EVENTS.values() if len(e)])
        alert = random.choice(list(event.values()))

      alert = copy(alert)
      alert.duration = duration

      # check two cases:
      # - alert is added to AM for <= the alert's duration
      # - alert is added to AM for > alert's duration
      for greater in (True, False):
        if greater:
          add_duration = duration + random.randint(1, 10)
        else:
          add_duration = random.randint(1, duration)
        show_duration = max(duration, add_duration)

        AM = AlertManager()
        for frame in range(duration+10):
          if frame < add_duration:
            AM.add_many(frame, [alert, ])
          AM.process_alerts(frame, set())

          shown = AM.current_alert != EmptyAlert
          should_show = frame <= show_duration
          assert shown == should_show, f"{frame=} {add_duration=} {duration=}"

      # check one case:
      # - if alert is re-added to AM before it ends the duration is extended
      if duration > 1:
        AM = AlertManager()
        show_duration = duration * 2
        for frame in range(duration * 2 + 10):
          if frame == 0:
            AM.add_many(frame, [alert, ])

          if frame == duration:
            # add alert one frame before it ends
            assert AM.current_alert == alert
            AM.add_many(frame, [alert, ])
          AM.process_alerts(frame, set())

          shown = AM.current_alert != EmptyAlert
          should_show = frame <= show_duration
          assert shown == should_show, f"{frame=} {duration=}"


  def test_aol_steer_limit_warning_is_independent_of_ordinary_warnings(self):
    event = log.OnroadEvent.EventName.steerSaturated
    alert_type = 'steerSaturated/warning'
    alerts = []
    state = SimpleNamespace(steeringPressed=False)
    axis = SimpleNamespace(lateral_active=True)
    sd = SimpleNamespace(aol_replay=True, aol_axis_decision=axis, events=Events(), AM=AlertManager(),
                         state_machine=SimpleNamespace(current_alert_types=[]))
    sd.events.add(event)
    SelfdriveD._append_aol_steer_limit_alert(cast(SelfdriveD, sd), state, alerts)
    assert not sd.state_machine.current_alert_types
    assert len(alerts) == 1 and alerts[0].alert_type == alert_type
    assert alerts[0].audible_alert == log.SelfdriveState.AudibleAlert.promptRepeat
    expected = EVENTS[event][ET.WARNING]
    assert isinstance(expected, Alert)
    assert alerts[0].visual_alert == expected.visual_alert

    sd.AM.add_many(0, alerts)
    sd.AM.process_alerts(0, {ET.WARNING})
    assert sd.AM.current_alert.alert_type == alert_type

    axis.lateral_active = False
    SelfdriveD._append_aol_steer_limit_alert(cast(SelfdriveD, sd), state, [])
    sd.AM.process_alerts(1, {ET.WARNING})
    assert sd.AM.current_alert == EmptyAlert

    axis.lateral_active = True
    state.steeringPressed = True
    alerts.clear()
    SelfdriveD._append_aol_steer_limit_alert(cast(SelfdriveD, sd), state, alerts)
    assert not alerts

    state.steeringPressed = False
    sd.state_machine.current_alert_types = [ET.WARNING]
    alerts = sd.events.create_alerts([ET.WARNING])
    SelfdriveD._append_aol_steer_limit_alert(cast(SelfdriveD, sd), state, alerts)
    assert len(alerts) == 1 and alerts[0].event_type == ET.WARNING
