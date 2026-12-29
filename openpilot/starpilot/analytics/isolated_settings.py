"""Usage-report settings snapshot in a short-lived child process, so its imports stay out of usage_stats."""

import base64
import sys
from collections.abc import Callable

from openpilot.starpilot.galaxy.isolated_analysis import IsolatedCancelled, IsolatedFailed, run, serve

WORKER = (sys.executable, '-m', 'openpilot.starpilot.analytics.isolated_settings')
TIMEOUT_SECONDS = 90.0


def collect_settings_isolated(cp, *, permitted: Callable[[], bool], timeout: float = TIMEOUT_SECONDS, worker=WORKER, **kwargs) -> dict:
  """collect_settings(Params(), cp) in a child that reads the same Params store."""
  request = {'car_params': base64.b64encode(cp.to_bytes()).decode() if cp is not None else None}
  try:
    result = run(request, permitted=permitted, timeout=timeout, worker=worker, **kwargs)
  except IsolatedCancelled:
    raise RuntimeError('Settings snapshot cancelled') from None
  except IsolatedFailed as error:
    raise RuntimeError(f'Settings snapshot failed: {error.kind}: {error}') from None
  if not isinstance(result, dict):
    raise RuntimeError('Settings snapshot is invalid')
  return result


def _job(request: dict, parent: int) -> dict:
  from openpilot.common.params import Params
  from openpilot.starpilot.analytics.settings import collect_settings
  raw = request.get('car_params')
  if raw is None:
    return collect_settings(Params(), None)
  from opendbc.car.structs import car
  with car.CarParams.from_bytes(base64.b64decode(raw)) as reader:
    return collect_settings(Params(), reader.as_builder())


if __name__ == '__main__':
  sys.exit(serve(_job))
