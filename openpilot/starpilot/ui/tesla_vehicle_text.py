"""Galaxy Vehicle page wording for a Tesla: Alpha Longitudinal and Wake comma with Tesla.

Other cars keep the shared wording. Galaxy saves switches without showing a confirmation dialog,
so the descriptions also say when changes take effect.

Alpha Longitudinal: when the Tesla reports active AEB, the safety code refuses the comma's speed commands
and passes the car's own through (opendbc safety tesla.h and tesla_hw1.h). What it unlocks differs:
Sync dashboard set speed exists only on a Model 3/Y (tesla_set_speed_feature), with the cable.

Wake comma with Tesla: the panda starts the comma when VCFRONT_vehiclePowerState leaves Off (Conditioning or
Accessory), instead of at Drive, which the Tesla enters when the brake is pressed (opendbc safety ignition.h).
"""

ALPHA_LONG_GAINS = ('Driving Modes', 'Driving Personalities', 'Speed Limit Controller', 'Curve Speed Controller')
WAKE_DESCRIPTION = 'Starts the comma when the Tesla powers up, including for climate control or accessory power.'
ALPHA_LONG_WARNING = ('StarPilot controls acceleration and braking instead of Traffic-Aware Cruise Control. ' +
                      'It may accelerate or brake unexpectedly. Even in End to End, it may brake too late for a bend ' +
                      'or fail to stop for traffic, red lights or stop signs. Watch the road and be ready to brake immediately. ' +
                      "Tesla's automatic emergency braking takes priority if it activates. Never rely on it to prevent a collision.")


def is_tesla(fingerprint) -> bool:
  return str(fingerprint).startswith('TESLA_')


def alpha_long_description(fingerprint) -> str:
  from opendbc.car.tesla.values import CAR
  gains = list(ALPHA_LONG_GAINS)
  if str(fingerprint) in (CAR.TESLA_MODEL_3, CAR.TESLA_MODEL_Y):
    gains.append('Sync dashboard set speed (with the CAN add-on cable)')
  return (ALPHA_LONG_WARNING + ' Changes apply from the next car start. ' +
          'Enables ' + ', '.join(gains[:-1]) + ' and ' + gains[-1] + '.')


def alpha_long_question(value) -> str:
  if value == 'On':
    return 'Turn on Alpha Longitudinal from the next car start? ' + ALPHA_LONG_WARNING
  return 'Turn off Alpha Longitudinal from the next car start? Traffic-Aware Cruise Control will control the speed again.'


def wake_question(value) -> str:
  return ('Start the comma when the Tesla powers up, from the next comma restart?' if value == 'On' else
          'Start the comma only when you press the brake, from the next comma restart?')
