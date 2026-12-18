import math

GAS_FACTOR_KEY = "HondaGasFactorParams"
WIND_FACTOR_KEY = "HondaWindFactorParams"
# Accord 11G CAN FD long only: the learned gas offset (owners with set_gas_alpha)
GAS_ALPHA_KEY = "HondaGasAlphaParams"


def _read_float(params, key, default):
  try:
    value = float(params.get(key, return_default=True))
  except (TypeError, ValueError, OverflowError, RuntimeError):
    return default
  return value if math.isfinite(value) else default


class BoschLearningParams:
  def __init__(self, params, owner):
    self.params = params
    self.owner = owner
    owner.set_factors(_read_float(params, GAS_FACTOR_KEY, 1.0), _read_float(params, WIND_FACTOR_KEY, 1.0))
    self.gas_alpha = hasattr(owner, "set_gas_alpha")
    if self.gas_alpha:
      owner.set_gas_alpha(_read_float(params, GAS_ALPHA_KEY, 0.0))
    self.saved = self._values()

  def _values(self):
    values = (self.owner.bosch_gas_factor, self.owner.bosch_wind_factor)
    return values + (self.owner.gas_alpha,) if self.gas_alpha else values

  def persist(self, frame):
    if frame > 0 and frame % 6000 == 0:
      # Learning only moves while openpilot drives the pedals; skip rewriting unchanged values.
      values = self._values()
      if values == self.saved:
        return
      self.params.put(GAS_FACTOR_KEY, values[0])
      self.params.put(WIND_FACTOR_KEY, values[1])
      if self.gas_alpha:
        self.params.put(GAS_ALPHA_KEY, values[2])
      self.saved = values
