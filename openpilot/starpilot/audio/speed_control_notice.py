"""Tell the driver that steering outlived openpilot longitudinal; never changes control authority."""
from opendbc.car.honda.values import HondaFlags

ALERT_TYPE = "speedControlOff/advisory"
EVENT_TYPE = "speedControlOff"

# A cancel followed at once by Set, or by switching steering off as well, needs no notice
DELAY_NS = 600_000_000
SHOW_NS = 4_000_000_000


def notice_supported(CP) -> bool:
  """Stock ACC shows on the dash that it switched off; with openpilot longitudinal only this screen can."""
  return bool(CP.brand == 'honda' and CP.flags & HondaFlags.BOSCH_CANFD and
              CP.openpilotLongitudinalControl and not CP.passive)


class SpeedControlNotice:
  def __init__(self):
    self.enabled = False
    self.ended_ns = 0

  def update(self, CP, *, enabled: bool, steering: bool, now_ns: int):
    if enabled or not notice_supported(CP):
      self.enabled, self.ended_ns = enabled, 0
      return None
    if self.enabled:
      self.enabled, self.ended_ns = False, now_ns
    elapsed = now_ns - self.ended_ns
    if not self.ended_ns or elapsed < DELAY_NS:
      return None
    # Steering that ends early retires the notice for good: it must never claim more than is true.
    if not steering or elapsed >= DELAY_NS + SHOW_NS:
      self.ended_ns = 0
      return None
    from openpilot.selfdrive.selfdrived.events import Alert, AlertSize, AlertStatus, AudibleAlert, Priority, VisualAlert
    # The disengage chime has already sounded; LOWER lets every warning take the screen.
    alert = Alert("Speed Control Off", "Steering is still on", AlertStatus.userPrompt, AlertSize.mid,
                  Priority.LOWER, VisualAlert.none, AudibleAlert.none, 0.)
    alert.alert_type, alert.event_type = ALERT_TYPE, EVENT_TYPE
    return alert
