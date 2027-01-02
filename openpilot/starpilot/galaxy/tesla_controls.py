"""Galaxy's view of the Tesla assignments. The shared feature still validates and writes every choice."""
from dataclasses import replace

from openpilot.starpilot.common.car_control_config import DEFAULT_BINDINGS, STALK_TAP, STALK_TAP_FULL, WHEEL_HOLDS, comma_speed, screen_reserved
from openpilot.starpilot.favorites.actions import DISENGAGE
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.feature_settings_state import FeatureRow
from openpilot.starpilot.ui.tesla_controls_feature import AOL_ACTION, AOL_KEY, OPTIONS, PREFIX, SCREEN, TeslaControlsFeature
from openpilot.starpilot.ui.tesla_set_speed_feature import CABLE_MISSING, addon_cable

AOL_NOTE = ('Always On Lateral on/off pauses or resumes steering when Always On Lateral is enabled. ' +
            'Assigning or removing it takes effect at the next car start.')
AOL_PENDING = 'The tap still controls steering for this drive. Your new choice applies at the next car start.'
LABELS = {'right_wheel_left': 'Nudge left', 'right_wheel_right': 'Nudge right',
          WHEEL_HOLDS['right_wheel_left']: 'Hold left', WHEEL_HOLDS['right_wheel_right']: 'Hold right',
          STALK_TAP: 'Half press', STALK_TAP_FULL: 'Full press', SCREEN: 'Three-finger tap'}
# One description at the top of each card says how its controls work; a row adds only what stops it acting as shown.
SCREEN_HELP = "Tap the Tesla's touchscreen with three fingers."
WHEEL_SECTION = ("The Tesla uses these to set its following distance. StarPilot sets its own following distance, so the 1 to 7 " +
                 "distance the Tesla's screen shows when you use them has no effect.")
# Without StarPilot speed control (Alpha Longitudinal off) the Tesla's own cruise uses that distance.
WHEEL_SECTION_STOCK = "The Tesla uses these to set its following distance."
STALK_SECTION_STOCK = ("These only work while cruise control is already on. With cruise off, a short pull starts cruise control " +
                       "instead. Holding the stalk down selects the dashboard speed limit.")
# With StarPilot speed control and the cable, the hold also runs Resume Speed Limit + Offset (car_control_config.FIXED_BINDINGS),
# which acts only while Speed Limit Controller has a limit. The Tesla still sets its own speed to its limit; only with Sync
# dashboard set speed on does the comma own the set speed, so SLC's limit plus offset replaces it (speed sync puts the Tesla
# back on the comma's number). With sync off the Tesla's number stays the set speed and SLC only caps beneath it.
STALK_SECTION = ("These only work while cruise control is already on. With cruise off, a short pull starts cruise control " +
                 "instead. Holding the stalk down sets the Tesla's cruise speed to the limit the Tesla detects. With Speed " +
                 "Limit Controller and Sync dashboard set speed on, StarPilot's limit plus offset replaces it.")
SET_SPEED_NEEDS = 'Turn on Sync dashboard set speed in Vehicle Settings to use this action.'

# The other saved settings a control can switch, under their names on their own pages. A two-way setting turns on and
# off; one with more choices steps to the next.
SETTING_OPTIONS = (('SpeedLimitController', 'Speed Limit Controller on/off'), ('ShowSpeedLimits', 'Show speed limit signs on/off'),
  ('SLCConfirmation', 'Confirm limits: next choice'), ('LaneCentering', 'Lane Centering on/off'),
  ('LaneCenteringPauseOnSignal', 'Lane Centering pause on signal on/off'), ('CurveSpeedController', 'Curve Speed Controller on/off'),
  ('CurveSpeedControllerNoLead', 'Curve Speed Controller pause while following on/off'), ('ShowCSCStatus', 'Show Curve status on/off'),
  ('AlwaysOnLateral', 'Enable Always On Lateral setting on/off'),
  ('CustomPersonalities', 'Custom Following and Jerk on/off'), ('DriverCamera', 'Driver Camera on Reverse on/off'),
  ('StockConfidenceBallWidget', 'Use StarPilot Widgets on/off'), ('HideLeadMarker', 'Lead Indicator on/off'),
  ('LeadInfo', 'Lead Info: next choice'), ('SignalMetrics', 'C4 amber signal border on/off'),
  ('BlindSpotMetrics', 'C4 red blind-spot border on/off'), ('CameraView', 'Camera View: next choice'))
LABEL_BY_ACTION = {**dict(SETTING_OPTIONS), DISENGAGE: 'Disengage StarPilot'}
# Persist the original labels so the same assignment still looks native on the comma.
DISPLAY = {label: LABEL_BY_ACTION.get(key, label) for label, key in OPTIONS.items() if key != 'NostalgiaMode'}
NATIVE = {label: original for original, label in DISPLAY.items()}
DEFAULTS = {key: DISPLAY[label] for label, key in OPTIONS.items() if label in DISPLAY}


class GalaxyTeslaControls(TeslaControlsFeature):
  def rows(self):
    # Keep eligibility, numeric limits, units and saved sources from the shared rows.
    controls = {row.key: row for row in super().rows() if row.key}
    if not controls:
      return []
    cp = self.owner.vehicle_params()
    missing = [CABLE_MISSING + '.'] if addon_cable(cp) is False else []
    own_speed = cp.openpilotLongitudinalControl
    sections = {'right_wheel_left': ('wheel', 'Right Scroll Wheel', WHEEL_SECTION if own_speed else WHEEL_SECTION_STOCK),
                STALK_TAP: ('stalk', 'Right stalk', STALK_SECTION if own_speed and not missing else STALK_SECTION_STOCK),
                SCREEN: ('screen', 'Tesla touchscreen', '')}
    owned = comma_speed(self.owner.params, cp)
    rows = []
    for name, label in LABELS.items():
      row = controls.get(PREFIX + name)
      if row is None:
        continue
      if name in sections:
        section, title, about = sections[name]
        rows.append(FeatureRow('heading:tesla_assign_' + section, title, '', reason=about))
      speed = controls.get(row.key + ':speed')
      notes = list(missing)
      tap, valid = None, row.value != 'Invalid saved assignments'
      default = DEFAULTS.get(DEFAULT_BINDINGS.get(name, {}).get('key') or '', 'Unassigned')
      choices = tuple(DISPLAY.get(choice, choice) for choice in row.choices if choice not in (AOL_ACTION, 'Toggle NostalgiaMode'))
      value = DISPLAY.get(row.value, row.value) if row.value in row.choices else 'Saved action no longer available'
      if name == SCREEN:
        notes.append(SCREEN_HELP)
        tap, readable = read_saved(self.owner.params, AOL_KEY, 8)
        valid = valid and readable and tap in (None, b'0', b'1')
        if AOL_ACTION in row.choices:
          default = AOL_ACTION
          choices += (AOL_ACTION,)
          if tap == b'1':
            value, speed = AOL_ACTION, None
          notes.append(AOL_PENDING if screen_reserved(cp) and tap != b'1' else AOL_NOTE)
      if not valid:
        value, speed = "Saved choices can't be read", None
      if speed and not missing and not owned:
        notes.append(SET_SPEED_NEEDS)
      rows.append(replace(row, label=label, value=value, choices=choices, available=row.available and valid,
                          reason=' '.join(notes), related_source=tap, default_value=default,
                          repair_value='Unassigned' if valid and value not in choices else ''))
      if speed:
        rows.append(replace(speed, label=label + ': set speed', default_value='30', related_source=tap, reason=' '.join(missing)))
    return rows

  def apply(self, request):
    if not request.key.endswith(':speed') and request.value != AOL_ACTION:
      if request.value not in NATIVE and request.value not in self.navigation_options():
        return False
      request = replace(request, value=NATIVE.get(request.value, request.value))
    if request.key in (PREFIX + SCREEN, PREFIX + SCREEN + ':speed'):
      return _TapWrite(self.owner, request.related_source).apply(request)
    return super().apply(request)


class _TapWrite(TeslaControlsFeature):
  """Recheck the separate tap switch whenever the shared writer checks authority, including under the lock."""
  def __init__(self, owner, expected):
    super().__init__(owner)
    self.expected = expected

  def allowed(self):
    return (super().allowed() and self.expected in (None, b'0', b'1') and
            read_saved(self.owner.params, AOL_KEY, 8) == (self.expected, True))
