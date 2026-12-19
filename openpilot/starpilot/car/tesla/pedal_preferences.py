"""One complete frozen snapshot of the working Dom Pre-AP pedal settings."""
import math
from dataclasses import dataclass, field
from opendbc.car.tesla.preap.pedal_contract import D, M1, MAX_ENABLED_RAW, PedalCalibration, float32
from openpilot.starpilot.saved_source import read_saved

KEYS = ('NAPPedalEnabled', 'NAPPedalCalibDone', 'NAPPedalCanBus', 'NAPPedalCalibFactor', 'NAPPedalCalibZero')


@dataclass(frozen=True)
class PedalSettings:
  enabled: bool = False
  valid: bool = True
  calibration: PedalCalibration | None = None
  personality: int = 1
  # Why saved settings were refused (startup log only; never compared, never used by a check).
  reason: str = field(default='', compare=False)


def check_calibration(done_raw, bus_raw, factor_raw, zero_raw):
  """The calibration startup would load from these saved bytes, and '' or the refusal reason. Pure. Unparsable bytes
  raise TypeError/ValueError/OverflowError, which read_pedal_settings maps to 'unparsable_or_read_error'."""
  if done_raw != b'1':
    return None, 'calib_not_done'
  if bus_raw not in (None, b'0', b'2'):
    return None, 'bad_can_bus'
  factor = float32(float(factor_raw if factor_raw is not None else b'1.0'))
  zero = float32(float(zero_raw if zero_raw is not None else b'0.0'))
  # Both references: the saved zero is the gas-onset point; 0 DI (coast) is one DI unit below it. They also
  # do not trust a calibration still at its default values (NAP).
  # BogPilot: a plausible factor (0.82-3.0) and a resting pedal below the command cap.
  if factor == 1.0 and zero == 0.0:
    return None, 'default_calibration'
  if not math.isfinite(factor) or not 0.82 <= factor <= 3.0:
    return None, 'factor_out_of_range'
  calibration = PedalCalibration(factor, float32(zero - 1.0 / factor), 0 if bus_raw == b'0' else 2)
  # BogPilot tests the saved onset point itself against the command limit.
  if not calibration.valid():
    return None, 'calibration_invalid'
  if (zero - D) / M1 >= MAX_ENABLED_RAW:
    return None, 'zero_at_command_limit'
  return calibration, ''


def read_pedal_settings(params):
  try:
    first = read_saved(params, 'NAPPedalEnabled', 8)
    if first in ((None, True), (b'0', True)):
      return PedalSettings()
    if first != (b'1', True):
      return PedalSettings(valid=False, reason='enabled_unreadable')
    # Detect concurrent multi-key edits; never read live settings in a controller.
    left = tuple(read_saved(params, name, 64) for name in KEYS)
    right = tuple(read_saved(params, name, 64) for name in KEYS)
    if left != right or not all(valid for _, valid in left) or left[0] != (b'1', True):
      return PedalSettings(enabled=True, valid=False, reason='unreadable_or_changing')
    raw = {name: value for name, (value, _) in zip(KEYS, left, strict=True)}
    calibration, reason = check_calibration(raw['NAPPedalCalibDone'], raw['NAPPedalCanBus'],
                                            raw['NAPPedalCalibFactor'], raw['NAPPedalCalibZero'])
    if calibration is None:
      return PedalSettings(enabled=True, valid=False, reason=reason)
    try:
      personality_raw, personality_valid = read_saved(params, 'LongitudinalPersonality', 64)
      personality = int(personality_raw) if personality_valid and personality_raw is not None else 1
    except (OSError, TypeError, ValueError, OverflowError):
      personality = 1
    return PedalSettings(True, True, calibration, personality if personality in (0, 1, 2) else 1)
  except (OSError, AttributeError, TypeError, ValueError, OverflowError):
    return PedalSettings(enabled=True, valid=False, reason='unparsable_or_read_error')
