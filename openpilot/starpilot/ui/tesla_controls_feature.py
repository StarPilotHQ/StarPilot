"""Vehicle input assignments shared by native settings and Galaxy."""
import json
from openpilot.starpilot.common.car_control_config import (PARAM, MAX_ASSIGNMENT_BYTES, MODELS, SPEED_SET, SPEED_RESUME, STALK_TAP,
  STALK_TAP_FULL, WHEEL_HOLDS, DEFAULT_BINDINGS, FIXED_BINDINGS, NO_ACTION, comma_speed, effective_bindings, parse_assignments,
  vehicle_supported, screen_reserved)
from openpilot.starpilot.favorites.actions import (BOOKMARK, CYCLE_PERSONALITY, EXPERIMENTAL, FORCE_COAST, PULSE_GLIDE, DISENGAGE, SELFIE,
                                                   SCREEN_OFF, TRAFFIC, SWITCHBACK, FEATURE_KEYS, APPEARANCE_KEYS)
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.ui.feature_settings_state import FeatureRow

PREFIX = 'tesla_input:'
SCREEN = 'screen_three_finger_tap'
# Always On Lateral on/off is only offered on the three-finger tap: the panda's own safety check watches that tap, and the
# choice is set up when the car starts (TeslaAOLScreenTap, saved on by default). This row is the only place it is chosen.
AOL_ACTION = 'Always On Lateral on/off'
AOL_KEY = 'TeslaAOLScreenTap'
AOL_NOTE = ('Always On Lateral on/off pauses or resumes steering when Always On Lateral is enabled. ' +
            'Assigning or removing it takes effect at the next car start.')
AOL_PENDING = 'The tap still controls steering for this drive. Your new choice applies at the next car start.'
# A Tesla shows only the controls StarPilot can use: the rest steer, signal, light, wipe or shift the car. The scroll and
# the right stalk's plain down and up stay the Tesla's own, and its hold is fixed (FIXED_BINDINGS), so none has a row.
TESLA_INPUTS = ('right_wheel_left', 'right_wheel_right', WHEEL_HOLDS['right_wheel_left'], WHEEL_HOLDS['right_wheel_right'],
                STALK_TAP, STALK_TAP_FULL, SCREEN)
ASSIGNABLE = tuple(name for name in TESLA_INPUTS if name not in FIXED_BINDINGS)
LABELS = {'right_wheel_left': 'Nudge left', WHEEL_HOLDS['right_wheel_left']: 'Hold left',
          'right_wheel_right': 'Nudge right', WHEEL_HOLDS['right_wheel_right']: 'Hold right',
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
# Every settings key these rows use (each control, and its speed when it is on Set Speed To).
KEYS = frozenset(PREFIX + name + suffix for name in TESLA_INPUTS for suffix in ('', ':speed'))
OPTIONS = {'Unassigned': '', 'Set Speed To': SPEED_SET, 'Resume Speed Limit + Offset': SPEED_RESUME, 'Cycle Driving Personality': CYCLE_PERSONALITY,
 'Bookmark': BOOKMARK, 'End to End': EXPERIMENTAL, 'Force Coasting': FORCE_COAST, 'Pulse and Glide': PULSE_GLIDE,
 'Disengage StarPilot': DISENGAGE, 'Take Comma Selfie': SELFIE, 'Toggle Screen Off': SCREEN_OFF, 'Traffic Mode': TRAFFIC, 'Switchback Mode': SWITCHBACK}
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
SETTING_LABELS = dict(SETTING_OPTIONS)
# NostalgiaMode is the Ioniq left paddle's pause: it does nothing on a Tesla.
for key in (*[k for keys in FEATURE_KEYS.values() for k in keys if k != 'NostalgiaMode'], *APPEARANCE_KEYS):
  if key not in OPTIONS.values():
    OPTIONS[SETTING_LABELS.get(key, 'Toggle ' + key)] = key


class TeslaControlsFeature:
  def __init__(self, owner):
    self.owner = owner

  def context(self):
    cp = self.owner.vehicle_params()
    raw, readable = read_saved(self.owner.params, PARAM, MAX_ASSIGNMENT_BYTES)
    doc = parse_assignments(raw) if readable else None
    # A saved document is a Model 3's or a Model Y's. The two have the same controls, so either car uses it, and the
    # next change saves it under this car.
    valid = doc is not None
    return cp, raw, doc, valid

  def allowed(self):
    return self.owner.authority('parked_preferences') and self.owner.authority('preferences') and vehicle_supported(self.owner.vehicle_params())

  def aol_supported(self, cp):
    from opendbc.car.tesla.screen_button import screen_tap_supported
    return screen_tap_supported(cp)

  def rows(self):
    cp, raw, doc, valid = self.context()
    if cp is None or cp.carFingerprint not in MODELS:
      return []
    from openpilot.starpilot.ui.tesla_set_speed_feature import CABLE_MISSING, addon_cable
    # Without the cable the same controls show, grayed: they act only on the vehicle bus the cable taps.
    missing = [CABLE_MISSING + '.'] if addon_cable(cp) is False else []
    rows = []
    metric, ok = read_saved(self.owner.params, 'IsMetric', 8)
    units_valid = ok and metric in (None, b'0', b'1')
    metric_on = metric == b'1'
    unit = 'km/h' if metric_on else 'mph'
    owned = comma_speed(self.owner.params, cp)
    own_speed = cp.openpilotLongitudinalControl
    sections = {'right_wheel_left': ('wheel', 'Right Scroll Wheel', WHEEL_SECTION if own_speed else WHEEL_SECTION_STOCK),
                STALK_TAP: ('stalk', 'Right stalk', STALK_SECTION if own_speed and not missing else STALK_SECTION_STOCK),
                SCREEN: ('screen', 'Tesla touchscreen', '')}
    bindings = effective_bindings(doc) if valid else {}
    for name in ASSIGNABLE:
      if name in sections:
        section, title, about = sections[name]
        rows.append(FeatureRow('heading:tesla_assign_' + section, title, '', reason=about))
      reserved = name == SCREEN and screen_reserved(cp)
      aol = name == SCREEN and self.aol_supported(cp)
      # The tap may have a saved switch even when there's no assignments document yet.
      tap, readable = read_saved(self.owner.params, AOL_KEY, 8) if name == SCREEN else (None, True)
      row_valid = valid and readable and tap in (None, b'0', b'1')
      aol_on = aol and tap == b'1'
      binding = bindings.get(name, {})
      key = binding.get('key', '')
      choice = next((name for name, value in OPTIONS.items() if value == key), 'Saved action no longer available')
      if aol_on:
        choice = AOL_ACTION
      show_speed = row_valid and key == SPEED_SET and not aol_on
      notes = [*missing, *([SCREEN_HELP] if name == SCREEN else []), *([SET_SPEED_NEEDS] if show_speed and not owned and not missing else []),
               *([AOL_PENDING] if reserved and not aol_on else [AOL_NOTE] if aol else [])]
      label = LABELS[name]
      # The Default button, as elsewhere in Galaxy: the tap starts on Always On Lateral on/off where the car offers it,
      # the controls in DEFAULT_BINDINGS on their action, the rest Unassigned.
      default_key = DEFAULT_BINDINGS.get(name, {}).get('key', '')
      default = AOL_ACTION if aol else next((option for option, value in OPTIONS.items() if value == default_key), 'Unassigned')
      choices = tuple(OPTIONS) + ((AOL_ACTION,) if aol else ())
      # An older assignment such as NostalgiaMode is outside the list, so native cycling needs a repair action.
      repair = 'Unassigned' if row_valid and choice not in choices else ''
      rows.append(FeatureRow(PREFIX + name, label, choice if row_valid else "Saved choices can't be read", raw,
        choices, available=self.allowed() and row_valid, reason=' '.join(notes), repair_value=repair, related_source=tap,
        default_value=default, vehicle_fingerprint=self.owner.vehicle_fingerprint()))
      if show_speed:
        value = binding.get('value')
        low, high = (8, 145) if metric_on else (5, 90)
        rows.append(FeatureRow(PREFIX + name + ':speed', label + ': set speed', str(value), raw, step=1., minimum=low, maximum=high,
          unit=unit, display_unit=unit, dependencies=(('IsMetric', metric),), available=self.allowed() and units_valid and not reserved,
          reason=' '.join(missing), default_value='30', related_source=tap, vehicle_fingerprint=self.owner.vehicle_fingerprint()))
    return rows

  def apply(self, request):
    cp, raw, doc, valid = self.context()
    name = request.key.removeprefix(PREFIX)
    numeric = name.endswith(':speed')
    if numeric:
      name = name[:-6]
    if not self.allowed() or not valid or name not in TESLA_INPUTS or name in FIXED_BINDINGS or request.expected != raw:
      return False
    fingerprint = self.owner.vehicle_fingerprint()
    if not request.vehicle_fingerprint or request.vehicle_fingerprint != fingerprint:
      return False
    tap = request.related_source
    if name == SCREEN and (tap not in (None, b'0', b'1') or numeric and (screen_reserved(cp) or tap == b'1' and self.aol_supported(cp))):
      return False
    updated = {**doc, 'vehicle': str(cp.carFingerprint), 'bindings': dict(doc['bindings'])}
    if numeric:
      metric, ok = read_saved(self.owner.params, 'IsMetric', 8)
      unit = 'km/h' if metric == b'1' else 'mph'
      low, high = (8, 145) if metric == b'1' else (5, 90)
      binding = updated['bindings'].get(name)
      if not ok or metric not in (None, b'0', b'1') or request.display_unit != unit or request.dependencies != (('IsMetric', metric),):
        return False
      try:
        value = float(request.value)
      except (TypeError, ValueError):
        return False
      if not low <= value <= high or binding is None or binding['key'] != SPEED_SET:
        return False
      updated['bindings'][name] = {**binding, 'value': value}
    else:
      aol = name == SCREEN and request.value == AOL_ACTION
      if aol and not self.aol_supported(cp):
        return False
      if (request.value not in OPTIONS and not aol) or request.dependencies or request.display_unit:
        return False
      key = '' if aol else OPTIONS[request.value]
      if key:
        updated['bindings'][name] = {'key': key, 'value': 30 if key == SPEED_SET else None, 'label': request.value}
      elif name in DEFAULT_BINDINGS:
        updated['bindings'][name] = {'key': NO_ACTION, 'value': None, 'label': 'Unassigned'}
      else:
        updated['bindings'].pop(name, None)

    def authorized():
      return (self.allowed() and self.owner.vehicle_fingerprint() == fingerprint and
        (name != SCREEN or read_saved(self.owner.params, AOL_KEY, 8) == (tap, True)) and
        (not numeric or read_saved(self.owner.params, 'IsMetric', 8) == (metric, True)))
    result = commit_exact(self.owner.params, key=PARAM, max_bytes=MAX_ASSIGNMENT_BYTES, expected=raw,
      raw=json.dumps(updated, separators=(',', ':'), allow_nan=False).encode(), authorized=authorized, temp_prefix='.tesla-input-')
    if not (result.committed and result.verified):
      return False
    if name == SCREEN and not numeric:
      # The tap's Always On Lateral on/off is its own saved switch, read when the car starts. It is on by default, so
      # another choice always saves it off.
      wanted = b'1' if request.value == AOL_ACTION else b'0'
      if tap != wanted:
        aol = commit_exact(self.owner.params, key=AOL_KEY, max_bytes=8, expected=tap, raw=wanted, authorized=authorized,
          temp_prefix='.tesla-screen-')
        return aol.committed and aol.verified
    return True
