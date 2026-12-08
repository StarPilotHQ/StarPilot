"""Original Pre-AP pedal chimes/regen prompt from the existing custom companion."""
from openpilot.cereal import log
from openpilot.selfdrive.selfdrived.events import Alert, ET, Priority, VisualAlert
from opendbc.car.tesla.preap.pedal_profile import qualified


def stock_radar_configured(cp):
  # Stock cruise (no pedal) on an admitted pre-AP profile with the radar retrofit configured.
  from opendbc.car.tesla.preap.aol import qualified as preap_qualified
  try:
    return bool(preap_qualified(cp) and not qualified(cp) and not cp.openpilotLongitudinalControl and not cp.radarUnavailable)
  except (AttributeError, TypeError, ValueError):
    return False


def stock_radar_companion(cp, radar_interface, cs_send):
  """card: in stock cruise with the radar configured, publish the receiver's status as in pedal mode (warning only)."""
  if not stock_radar_configured(cp):
    return None
  from openpilot.cereal import messaging
  radar = getattr(radar_interface, 'preap', None)
  companion = messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=int(cs_send.logMonoTime))
  companion.starpilotCarState.sourceCarStateMonoTime = int(cs_send.logMonoTime)
  companion.starpilotCarState.preapRadarStatus = int(radar.status()) if radar is not None else 0
  return companion


def pedal_companion(internal, radar_interface, cs_send):
  """card: in pedal mode, publish the pedal state and the radar receiver's status for selfdrived."""
  from openpilot.cereal import messaging
  radar = getattr(radar_interface, 'preap', None)
  companion = messaging.new_message('starpilotCarState', valid=bool(cs_send.valid), logMonoTime=int(cs_send.logMonoTime))
  companion.starpilotCarState.sourceCarStateMonoTime = int(cs_send.logMonoTime)
  companion.starpilotCarState.pedalLongActive = bool(internal.enableLongControl)
  companion.starpilotCarState.pedalMaxRegen = internal.pccEvent == 'pedalMaxRegen'
  companion.starpilotCarState.preapRadarStatus = int(radar.status()) if radar is not None else 0
  return companion


class PedalStatusConsumer:
  def __init__(self, cp, *, radar_only=False):
    # radar_only: the stock-cruise radar warning alone; the pedal chimes and regen prompt stay pedal-only.
    self.radar_only = bool(radar_only)
    self.enabled = stock_radar_configured(cp) if self.radar_only else qualified(cp)
    self.session = None
    self.previous = False
    self.stamp = 0

  def update(self, sm, *, now_ns, session, car_state=None, source_ns=None, source_valid=False):
    try:
      if not self.enabled or not session:
        return []
      cs = sm['carState'] if car_state is None else car_state
      status = sm['starpilotCarState']
      stamp = sm.logMonoTime['carState'] if source_ns is None else source_ns
      valid = (sm.valid['carState'] and sm.alive['carState']) if car_state is None else source_valid
      if (not valid or not sm.valid['starpilotCarState'] or not sm.alive['starpilotCarState'] or
          not cs.canValid or cs.canTimeout or not 0 < stamp == sm.logMonoTime['starpilotCarState'] ==
          status.sourceCarStateMonoTime <= now_ns <= stamp + 100_000_000):
        return []
      if session != self.session:
        self.session, self.previous, self.stamp = session, False, 0
      if stamp <= self.stamp:
        return []
      self.stamp = stamp
      if getattr(self, 'radar_only', False):
        return [radar_alert(status.preapRadarStatus == 2)] if status.preapRadarStatus else []
      active = bool(cs.cruiseState.enabled and status.pedalLongActive)
      alerts = []
      if active != self.previous:
        alerts.append(pedal_alert('engaged' if active else 'disengaged'))
      if status.pedalMaxRegen and active:
        alerts.append(pedal_alert('maxRegen'))
      if status.preapRadarStatus:
        alerts.append(radar_alert(status.preapRadarStatus == 2))
      self.previous = active
      return alerts
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
      return []


def pedal_alert(kind):
  regen = kind == 'maxRegen'
  active = kind == 'engaged'
  alert = Alert('Max Regen Being Used' if regen else 'Pedal Cruise Engaged' if active else 'Pedal Cruise Disengaged', '',
    log.SelfdriveState.AlertStatus.userPrompt if regen else log.SelfdriveState.AlertStatus.normal,
    log.SelfdriveState.AlertSize.small, Priority.HIGH if regen else Priority.LOW,
    VisualAlert.steerRequired if regen else VisualAlert.none,
    log.SelfdriveState.AudibleAlert.prompt if regen else log.SelfdriveState.AudibleAlert.engage if active else
    log.SelfdriveState.AudibleAlert.disengage, 2. if regen else .8)
  alert.event_type = ET.WARNING
  alert.alert_type = f'teslaPreapPedal/{kind}/{ET.WARNING}'
  return alert


def radar_alert(silent):
  # Warning only, as BogPilot's preapRadarNotReady: never NO_ENTRY, SOFT_DISABLE or IMMEDIATE_DISABLE.
  alert = Alert('Radar Silent' if silent else 'Radar Not Ready', 'Using Camera Lead',
    log.SelfdriveState.AlertStatus.userPrompt if silent else log.SelfdriveState.AlertStatus.normal,
    log.SelfdriveState.AlertSize.small, Priority.LOW if silent else Priority.LOWEST,
    VisualAlert.none, log.SelfdriveState.AudibleAlert.none, .2)
  alert.event_type = ET.WARNING
  alert.alert_type = f"teslaPreapRadar/{'silent' if silent else 'notReady'}/{ET.WARNING}"
  return alert
