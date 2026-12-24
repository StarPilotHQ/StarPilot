from dataclasses import dataclass

from opendbc.car.hyundai.values import CAR


@dataclass(frozen=True)
class WheelSettingsPolicy:
  settings_supported: bool = True
  fixed_cruise_buttons: bool = False
  explicit_latch: bool = True
  distance_pause_only: bool = True
  paddle_pause: bool = True
  runtime_supported: bool = False
  lkas_button_supported: bool = True
  auxiliary_lkas_supported: bool = False


def supports_ioniq6_configuration(cp) -> bool:
  return bool(cp is not None and cp.brand == 'hyundai' and cp.carFingerprint == CAR.HYUNDAI_IONIQ_6 and
              not cp.notCar and not cp.passive and not cp.dashcamOnly)


def supports_long_configuration(cp) -> bool:
  return bool(cp is not None and not cp.notCar and not cp.passive and not cp.dashcamOnly and
              (supports_ioniq6_configuration(cp) or cp.alphaLongitudinalAvailable or cp.openpilotLongitudinalControl))


def configuration_wheel_policy(cp) -> WheelSettingsPolicy | None:
  return WheelSettingsPolicy() if supports_ioniq6_configuration(cp) else None


def configuration_media_supported(cp) -> bool:
  return (supports_ioniq6_configuration(cp) or
          bool(cp is not None and cp.brand == 'hyundai' and cp.carFingerprint == CAR.KIA_EV6 and
               not cp.notCar and not cp.passive and not cp.dashcamOnly))


# Only these Alpha Long senders generate a separate, constant unavailable
# icon (the Stinger: the FCA11/FCA12 status behind its cluster light). Never change AEB_SETTING or edit a factory/interceptor display.
AEB_ICON_KEYS = {CAR.HYUNDAI_IONIQ_5_PE: "Ioniq5PeHideAebOffIcon", CAR.KIA_EV9: "Ev9HideAebOffIcon",
                CAR.KIA_STINGER_2022: "StingerHideAebOffIcon"}


def aeb_icon_key(cp):
  if cp is None or getattr(cp, 'carFingerprint', None) not in AEB_ICON_KEYS:
    return None
  from opendbc.car.hyundai import ev9_longitudinal, ioniq5pe_long_profile
  try:
    if cp.carFingerprint == CAR.KIA_STINGER_2022:
      supported = cp.brand == 'hyundai' and not (cp.passive or cp.notCar or cp.dashcamOnly) and cp.openpilotLongitudinalControl
      return AEB_ICON_KEYS[cp.carFingerprint] if supported else None
    if (cp.brand != 'hyundai' or cp.passive or cp.notCar or cp.dashcamOnly or not cp.openpilotLongitudinalControl or
        len(cp.safetyConfigs) != 1 or cp.safetyConfigs[0].safetyParam & 0x8000):
      return None
    profile = ev9_longitudinal if cp.carFingerprint == CAR.KIA_EV9 else ioniq5pe_long_profile
    return AEB_ICON_KEYS[cp.carFingerprint] if profile.qualified(cp) else None
  except (AttributeError, TypeError, ValueError):
    return None


def hide_aeb_off_icon(cp, params):
  from openpilot.starpilot.saved_source import read_saved
  key = aeb_icon_key(cp)
  return key is not None and read_saved(params, key, 8) == (b'1', True) and read_saved(params, "SafeMode", 8) in ((None, True), (b'0', True))


def apply_aeb_icon(owner, request):
  from openpilot.starpilot.saved_document import commit_exact
  if not request.confirmation or request.value not in ('On', 'Off') or request.dependencies or request.expected not in (None, b'0', b'1'):
    return False

  def authorized():
    return (owner.authority('parked_preferences') and request.key == aeb_icon_key(owner.vehicle_params()) and
            request.vehicle_fingerprint == owner.vehicle_fingerprint())

  return commit_exact(owner.params, key=request.key, max_bytes=8, expected=request.expected,
                      raw=b'1' if request.value == 'On' else b'0', authorized=authorized, temp_prefix='.aeb-icon-').verified
