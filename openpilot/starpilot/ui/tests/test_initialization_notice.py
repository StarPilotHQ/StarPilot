from openpilot.selfdrive.selfdrived.events import AudibleAlert, ET, EventName, Events


def test_initialization_is_visible_without_an_enable_request():
  events = Events()
  events.add(EventName.selfdriveInitializing)
  assert events.contains(ET.NO_ENTRY)
  assert not events.contains(ET.ENABLE)
  alerts = events.create_alerts([ET.PERMANENT])
  assert len(alerts) == 1
  assert alerts[0].alert_text_1 == "System Initializing"
  assert alerts[0].audible_alert == AudibleAlert.none
  assert alerts[0].alert_size != 0
  events.clear()
  assert events.create_alerts([ET.PERMANENT]) == []


def test_initialization_does_not_change_engagement_refusal():
  events = Events()
  events.add(EventName.selfdriveInitializing)
  alerts = events.create_alerts([ET.NO_ENTRY])
  assert len(alerts) == 1
  assert alerts[0].alert_text_1 == "openpilot Unavailable"
  assert alerts[0].alert_text_2 == "System Initializing"
  assert alerts[0].audible_alert == AudibleAlert.refuse


def test_carnival_recovery_requires_current_refusal_at_rest(tmp_path, monkeypatch):
  from types import SimpleNamespace as NS
  from openpilot.starpilot.car import hyundai
  from openpilot.starpilot.ui.runtime_snapshot import carnival_recovery_notice
  from openpilot.starpilot.ui.onroad_state import AlertSize
  monkeypatch.setattr(hyundai, 'carnival_stock_hold', lambda: tmp_path / "hold")
  cp = NS(openpilotLongitudinalControl=True, pcmCruise=False, safetyConfigs=[NS(safetyParam=0x28b4)])
  cs = NS(standstill=True, canValid=True, canTimeout=False, gearShifter='park', brakePressed=True)
  def notice():
    return carnival_recovery_notice(cp, cs, 100, 200)
  for invalid in (None, "bad", "99", "201"):
    if invalid is not None:
      hyundai.carnival_refusal_notice().write_text(invalid)
    assert notice().size == AlertSize.NONE
  hyundai.carnival_refusal_notice().write_text("150")
  assert "Stay in Park" in notice().text2
  cs.gearShifter = 'drive'
  assert "Park safely" in notice().text2
  cs.standstill = False
  assert notice().size == AlertSize.NONE
  cs.standstill = True
  cs.canValid = False
  assert notice().size == AlertSize.NONE
  cs.canValid = True
  cp.pcmCruise = True
  assert notice().size == AlertSize.NONE
  assert not hyundai.carnival_stock_hold().exists()
