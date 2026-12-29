import json
import math
import os
import threading
from pathlib import Path

from openpilot.common.swaglog import cloudlog

GAS_FACTOR_KEY = "HondaGasFactorParams"
WIND_FACTOR_KEY = "HondaWindFactorParams"

# Accord 11G CAN FD long only: the learned gas offset (owners with set_gas_alpha). It lives in its own file, not in a
# Params key: the device runs the prebuilt params library, which only knows upstream's keys, and an unknown key raises.
GAS_ALPHA_VERSION = 1


def gas_alpha_path() -> Path:
  if os.environ.get("STARPILOT_HONDA_GAS_ALPHA_PATH"):  # tests and tools never touch the car's own file
    return Path(os.environ["STARPILOT_HONDA_GAS_ALPHA_PATH"])
  if os.path.isdir("/data"):
    return Path("/data/starpilot/honda_canfd_gas_alpha.json")
  return Path(os.path.expanduser("~/.comma/starpilot/honda_canfd_gas_alpha.json"))


def _finite(value, default):
  try:
    value = float(value)
  except (TypeError, ValueError, OverflowError):
    return default
  return value if math.isfinite(value) else default


def _read_float(params, key, default):
  # Learning is optional: a missing or unreadable value, or a key the params library doesn't know, starts from the
  # default instead of stopping the car process.
  try:
    return _finite(params.get(key, return_default=True), default)
  except Exception:
    cloudlog.exception(f"Honda learning: cannot read {key}")
    return default


def _read_gas_alpha(path, car):
  try:
    data = json.loads(path.read_text())
    if data.get("version") != GAS_ALPHA_VERSION or data.get("car") != car:
      return 0.0
    return _finite(data.get("gas_alpha"), 0.0)
  except FileNotFoundError:
    return 0.0
  except (OSError, ValueError, TypeError, AttributeError):
    cloudlog.exception("Honda learning: cannot read the saved gas offset")
    return 0.0


def _write_gas_alpha(path, car, gas_alpha):
  path.parent.mkdir(parents=True, exist_ok=True)
  tmp = path.with_suffix(".tmp")
  tmp.write_text(json.dumps({"version": GAS_ALPHA_VERSION, "car": car, "gas_alpha": gas_alpha}))
  os.replace(tmp, path)


def _normal_priority():
  # A new thread inherits card's realtime priority and core; saving a file must not compete with the control loop.
  try:
    os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    os.sched_setaffinity(0, range(os.cpu_count() or 1))
  except (AttributeError, OSError):
    pass


class BoschLearningParams:
  def __init__(self, params, owner, path=None):
    self.params = params
    self.owner = owner
    owner.set_factors(_read_float(params, GAS_FACTOR_KEY, 1.0), _read_float(params, WIND_FACTOR_KEY, 1.0))
    self.gas_alpha = hasattr(owner, "set_gas_alpha")
    self.path = path if path is not None else gas_alpha_path()
    self.car = str(getattr(getattr(owner, "CP", None), "carFingerprint", ""))
    if self.gas_alpha:
      owner.set_gas_alpha(_read_gas_alpha(self.path, self.car))
    self.saved = self._values()
    self.writer: threading.Thread | None = None

  def _values(self):
    values = (self.owner.bosch_gas_factor, self.owner.bosch_wind_factor)
    return values + (self.owner.gas_alpha,) if self.gas_alpha else values

  def persist(self, frame):
    if frame > 0 and frame % 6000 == 0:
      # Learning only moves while openpilot drives the pedals; skip rewriting unchanged values.
      values = self._values()
      if values == self.saved:
        return
      # Runs inside the 100 Hz car controller: a failed save is logged and retried next minute, never raised.
      try:
        self.params.put(GAS_FACTOR_KEY, values[0])
        self.params.put(WIND_FACTOR_KEY, values[1])
      except Exception:
        cloudlog.exception("Honda learning: cannot save the learned values")
        return
      if self.gas_alpha and values[2] != self.saved[2]:
        self.saved = values[:2] + self.saved[2:]
        self._save_gas_alpha(values)
      else:
        self.saved = values

  def _save_gas_alpha(self, values):
    # In a thread: a slow storage write here once held up the control loop for 48 ms (2026-12-25), long enough to
    # trip the communication check. params.put above already writes in the background.
    if self.writer is not None and self.writer.is_alive():
      return  # the last save is still waiting for storage; try again next minute

    def write():
      _normal_priority()
      try:
        _write_gas_alpha(self.path, self.car, values[2])
        self.saved = values
      except Exception:
        cloudlog.exception("Honda learning: cannot save the gas offset")

    try:
      self.writer = threading.Thread(target=write, name="honda_gas_alpha", daemon=True)
      self.writer.start()
    except RuntimeError:
      self.writer = None
      cloudlog.exception("Honda learning: cannot start saving the gas offset")
