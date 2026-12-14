"""Saved screen gestures for a detected Tesla Vehicle CAN connection."""
from openpilot.starpilot.drive_state.tesla_park import PARAM as PARK_KEY, supported as park_supported
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.feature_settings_state import FeatureRow


# The three-finger tap's Always On Lateral on/off is chosen on the tap's own row in Wheel Controls (tesla_controls_feature.py).
KEYS = frozenset(('TeslaAOLDisengageOnBrake', PARK_KEY))
ROWS = (
  ('TeslaAOLDisengageOnBrake', 'Disengage AOL on Brake',
   'Pressing the brake disarms Always On Lateral. ' +
   'Turn off to keep steering armed during braking. Applies after the next startup.'),
  (PARK_KEY, 'Go Offroad in Park',
   'Switch to Offroad after 3 seconds in Park with driving controls disengaged. Shift to Reverse or Drive to return to Auto.'),
)


class TeslaScreenFeature:
  def __init__(self, owner):
    self.params = owner.params
    self.authority = owner.authority
    self.vehicle_params = owner.vehicle_params
    self.vehicle_fingerprint = owner.vehicle_fingerprint

  def capability(self, key=None):
    from opendbc.car.tesla.screen_button import modern_aol_supported
    cp = self.vehicle_params()
    supported = park_supported(cp) if key == PARK_KEY else modern_aol_supported(cp)
    if not supported and not (key is None and park_supported(cp)):
      return None
    return (str(cp.carFingerprint), str(cp.brand), int(cp.flags), bool(cp.openpilotLongitudinalControl),
            bool(cp.pcmCruise), int(cp.alternativeExperience),
            tuple((str(config.safetyModel), int(config.safetyParam)) for config in cp.safetyConfigs))

  def rows(self, parked):
    rows = []
    for key, label, reason in ROWS:
      capability = self.capability(key)
      if capability is None:
        continue
      raw, readable = read_saved(self.params, key, 8)
      valid = readable and raw in (None, b'0', b'1')
      rows.append(FeatureRow(key, label, ('On' if raw == b'1' else 'Off') if valid else 'Invalid saved choice',
                             source=raw, choices=('Off', 'On') if valid else (), default_value='Off',
                             available=parked and self.authority('parked_preferences') and valid,
                             reason=reason if valid else 'Invalid saved choice', capability=capability))
    return tuple(rows)

  def apply(self, request):
    if (request.key not in KEYS or request.value not in ('Off', 'On') or not request.confirmation or
        request.expected not in (None, b'0', b'1') or request.dependencies or request.related_source is not None or
        request.display_unit or request.direction):
      return False

    def authorized():
      return (self.authority('parked_preferences') and bool(request.vehicle_fingerprint) and
              self.vehicle_fingerprint() == request.vehicle_fingerprint and request.capability is not None and
              self.capability(request.key) == request.capability)

    result = commit_exact(self.params, key=request.key, max_bytes=8, expected=request.expected,
                          raw=b'1' if request.value == 'On' else b'0', authorized=authorized, temp_prefix='.tesla-screen-')
    return result.committed and result.verified
