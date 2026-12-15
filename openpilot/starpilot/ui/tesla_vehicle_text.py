"""Galaxy Vehicle page wording for a Tesla: Alpha Longitudinal and Wake comma with Tesla.

Other cars keep the shared wording. When a change applies is left to Galaxy's restart reminder (galaxy/restart_needs.py)
and the confirmation question.

Alpha Longitudinal: every Tesla that offers it keeps the car's own emergency braking. While the Tesla's AEB is active
the safety code refuses the comma's speed commands and passes the car's own through (opendbc safety tesla.h and
tesla_hw1.h), so the shared "May disable factory Automatic Emergency Braking" does not apply. What it unlocks differs:
Sync dashboard set speed exists only on a Model 3/Y (tesla_set_speed_feature), with the cable.

Wake comma with Tesla: the panda starts the comma when VCFRONT_vehiclePowerState leaves Off (Conditioning or
Accessory), instead of at Drive, which the Tesla enters when the brake is pressed (opendbc safety ignition.h).
"""

ALPHA_LONG_GAINS = ('Driving Modes', 'Driving Personalities', 'Speed Limit Controller', 'Curve Speed Controller')
WAKE_DESCRIPTION = ('Boots the Comma whenever Tesla is woken up. This includes: Activating Climate, Sentry mode being on or when ' +
                    'Keep accessory power on is turned on.')


def is_tesla(fingerprint) -> bool:
  return str(fingerprint).startswith('TESLA_')


def alpha_long_description(fingerprint) -> str:
  from opendbc.car.tesla.values import CAR
  gains = list(ALPHA_LONG_GAINS)
  if str(fingerprint) in (CAR.TESLA_MODEL_3, CAR.TESLA_MODEL_Y):
    gains.append('Sync dashboard set speed')
  return ('Lets StarPilot control acceleration and braking instead of Traffic-Aware Cruise Control. Turn it on to use ' +
          ', '.join(gains[:-1]) + ' and ' + gains[-1] + ', and to let End to End slow for bends, stop signs and red lights. ' +
          "The Tesla's own emergency braking still works.")


def alpha_long_question(value) -> str:
  if value == 'On':
    return ('Turn on Alpha Longitudinal from the next car start? StarPilot will control acceleration and braking instead ' +
            "of Traffic-Aware Cruise Control. The Tesla's own emergency braking still works.")
  return 'Turn off Alpha Longitudinal from the next car start? Traffic-Aware Cruise Control will control the speed again.'


def wake_question(value) -> str:
  return ('Start the comma when the Tesla powers up, from the next comma restart?' if value == 'On' else
          'Start the comma only when you press the brake, from the next comma restart?')
