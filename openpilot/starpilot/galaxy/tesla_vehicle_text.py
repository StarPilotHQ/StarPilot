"""Galaxy Vehicle page wording for a Tesla: Alpha Longitudinal and Wake comma with Tesla.

Other cars keep the shared wording. Galaxy saves switches without showing a confirmation dialog,
so the descriptions also say when changes take effect.

Alpha Longitudinal: when the Tesla reports active AEB, the safety code refuses the comma's speed commands
and passes the car's own through (opendbc safety tesla.h and tesla_hw1.h). What it unlocks differs:
Sync dashboard set speed exists only on a Model 3/Y (tesla_set_speed_feature), with the cable.

Wake comma with Tesla: the panda starts the comma when VCFRONT_vehiclePowerState leaves Off (Conditioning or
Accessory), instead of at Drive, which the Tesla enters when the brake is pressed (opendbc safety ignition.h).
"""

from dataclasses import replace

from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.feature_settings_state import FeatureRow
from openpilot.starpilot.ui import tesla_set_speed_feature as speed

ALPHA_LONG_GAINS = ('Driving Modes', 'Driving Personalities', 'Speed Limit Controller', 'Curve Speed Controller')
WAKE_DESCRIPTION = 'Starts the comma when the Tesla powers up, including for climate control or accessory power.'
ALPHA_LONG_PURPOSE = ('StarPilot takes over acceleration and braking from Traffic-Aware Cruise Control. ' +
                      'It adjusts your speed to follow traffic. In End to End, it can also slow for bends ' +
                      'and try to stop at red lights and stop signs.')
ALPHA_LONG_WARNING = ('StarPilot may accelerate or brake unexpectedly. It may brake too late for a bend ' +
                      'or fail to stop for traffic, red lights or stop signs.\n\nWatch the road and be ready to brake immediately. ' +
                      "Tesla's automatic emergency braking takes priority if it activates. Never rely on it to prevent a collision.")


def is_tesla(fingerprint) -> bool:
  return str(fingerprint).startswith('TESLA_')


def alpha_long_description(fingerprint) -> str:
  from opendbc.car.tesla.values import CAR
  gains = list(ALPHA_LONG_GAINS)
  if str(fingerprint) in (CAR.TESLA_MODEL_3, CAR.TESLA_MODEL_Y):
    gains.append('Sync dashboard set speed (with the CAN add-on cable)')
  features = ', '.join(gains[:-1]) + ' and ' + gains[-1]
  return f'{ALPHA_LONG_PURPOSE}\n\nThis enables {features}. Changes apply from the next car start.\n\n{ALPHA_LONG_WARNING}'


def alpha_long_question(value, fingerprint) -> str:
  if value == 'On':
    return 'Turn on Alpha Longitudinal?\n\n' + alpha_long_description(fingerprint)
  return 'Turn off Alpha Longitudinal from the next car start? Traffic-Aware Cruise Control will control the speed again.'


def wake_question(value) -> str:
  return ('Start the comma when the Tesla powers up, from the next comma restart?' if value == 'On' else
          'Start the comma only when you press the brake, from the next comma restart?')


RESTART_NEEDED = 'Available after the next car start'
CABLE_HELP = ("An optional cable that is not an official comma part. It lets you assign actions to the right scroll wheel, " +
              "the right stalk and a three-finger tap on the Tesla's screen. With Alpha Longitudinal on, the comma can also set " +
              "the speed on the Tesla's dashboard, so Speed Limit Controller can change your set speed.")
CABLE_INSTALL = ("The seller supports left-hand-drive Model 3 and Model Y with HW3 or HW4 only. " +
                 "See the install guide for the harness and right A-pillar connections. Detection runs at car startup.")
SYNC_LABEL = 'Sync dashboard set speed'
# Speed sync acts only while the Tesla's units match the comma's (opendbc tesla speed_sync), so the driver is told.
SYNC_HELP = ("StarPilot sets the Tesla's cruise speed to match its own. The dashboard can take a second or two to catch up. " +
             "Use the same speed units on the Tesla and the comma.")

BRAKE_HELP = ('From the next car start, braking also stops steering assistance.\n' +
              'With this off, Always On Lateral can keep steering when you brake.')
COOP_HELP = ('Light steering input adjusts the assisted steering angle.\n' +
             'A firm turn disengages StarPilot. Applies from the next car start.')


def vehicle_rows(rows, params):
  """Keep the owner's availability and error states. Move the cable status to the last card."""
  hardware = []
  for row in rows:
    if row.status and row.label == 'Tesla CAN add-on cable':
      detected = row.value == 'Detected'
      hardware = [FeatureRow('heading:tesla_cable', 'Hardware', ''),
                  replace(row, reason=CABLE_HELP, links=() if detected else row.links)]
      if not detected:
        hardware.append(FeatureRow('', 'Fitting the cable', '', reason=CABLE_INSTALL, status=True))
      continue
    if row.key == speed.SYNC:
      reason = row.reason.replace(speed.SYNC_HELP, SYNC_HELP).replace(speed.RESTART_NEEDED, RESTART_NEEDED)
      if reason.startswith(speed.LONG_MISSING) and not row.capability[3] and read_saved(params, 'AlphaLongitudinalEnabled', 8) == (b'1', True):
        reason = 'Alpha Longitudinal is saved on but inactive. Check again at the next car start.\n' + SYNC_HELP
      row = replace(row, label=SYNC_LABEL, reason=reason)
    elif row.key == 'TeslaWakeOnCAN':
      row = replace(row, label='Wake comma with Tesla')
    elif row.key == 'TeslaAOLDisengageOnBrake' and row.choices:
      row = replace(row, reason=BRAKE_HELP)
    elif row.key == 'TeslaCoopSteering' and row.choices:
      row = replace(row, reason=COOP_HELP)
    yield row
  yield from hardware


def question(request):
  if request.value not in ('On', 'Off'):
    return None
  if request.key == 'TeslaWakeOnCAN':
    return wake_question(request.value)
  if request.key == 'AlphaLongitudinalEnabled' and is_tesla(request.vehicle_fingerprint):
    return alpha_long_question(request.value, request.vehicle_fingerprint)
  if request.key == 'TeslaCoopSteering':
    verb = 'Enable' if request.value == 'On' else 'Disable'
    return f'{verb} Tesla Co-op Steering the next time the car starts?'
  if request.key == 'TeslaAOLDisengageOnBrake':
    return ('Stop Always On Lateral when braking from the next car start?' if request.value == 'On' else
            'Allow Always On Lateral to keep steering during braking from the next car start?')
  if request.key == speed.SYNC:
    return ("Use StarPilot's set speed for Tesla cruise control?" if request.value == 'On' else
            "Use the Tesla's cruise speed as StarPilot's set speed?")
  return None
