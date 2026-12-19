"""Pre-AP CarParams verdicts are cached only for CarParams a car process froze.

card freezes its own CarParams at its first frame (they are fixed by then). Every other CarParams, including the ones
tests build and then change, must be evaluated afresh on every call.
"""
import pytest

from opendbc.car import structs
from opendbc.car.tesla.preap import cp_cache
from opendbc.car.tesla.preap.aol import qualified as aol_qualified
from opendbc.car.tesla.preap.pedal_profile import qualified as pedal_qualified


@pytest.fixture(autouse=True)
def _thaw():
  cp_cache.thaw()
  yield
  cp_cache.thaw()


def test_unfrozen_is_evaluated_every_call():
  calls = []
  cp = object()
  assert cp_cache.cached(cp, 'k', lambda: calls.append(1) or True) is True
  assert cp_cache.cached(cp, 'k', lambda: calls.append(1) or False) is False
  assert len(calls) == 2


def test_frozen_is_evaluated_once_per_key():
  calls = []
  cp = object()
  cp_cache.freeze(cp)
  for _ in range(5):
    assert cp_cache.cached(cp, 'a', lambda: calls.append('a') or 1) == 1
    assert cp_cache.cached(cp, 'b', lambda: calls.append('b') or 2) == 2
  assert calls == ['a', 'b']


def test_freeze_is_per_object_and_ignores_none():
  frozen, other = object(), object()
  cp_cache.freeze(frozen, None)
  cp_cache.cached(frozen, 'k', lambda: 1)
  calls = []
  for _ in range(3):
    cp_cache.cached(other, 'k', lambda: calls.append(1) or 2)
  assert len(calls) == 3


def test_unfrozen_carparams_are_reevaluated_on_every_call(monkeypatch):
  from opendbc.car.tesla.preap import pedal_profile
  calls = []
  monkeypatch.setattr(pedal_profile, '_qualified', lambda cp: calls.append(cp.brand) or cp.brand == 'tesla')
  cp = structs.CarParams(brand='tesla', carFingerprint='TESLA_MODEL_S_PREAP')
  assert pedal_qualified(cp) is True
  cp.brand = 'honda'  # tests build and change CarParams: an unfrozen one never returns a stale verdict
  assert pedal_qualified(cp) is False
  assert calls == ['tesla', 'honda']


def test_frozen_carparams_are_evaluated_once(monkeypatch):
  from opendbc.car.tesla.preap import pedal_profile
  calls = []
  monkeypatch.setattr(pedal_profile, '_qualified', lambda cp: calls.append(1) or True)
  cp = structs.CarParams(brand='tesla', carFingerprint='TESLA_MODEL_S_PREAP')
  cp_cache.freeze(cp)
  assert all(pedal_qualified(cp) for _ in range(10))
  assert calls == [1]


def test_frozen_verdicts_match_the_uncached_ones():
  cp = structs.CarParams(brand='tesla', carFingerprint='TESLA_MODEL_S_PREAP')
  expected = (pedal_qualified(cp), aol_qualified(cp), aol_qualified(cp, marked_only=True))
  cp_cache.freeze(cp)
  for _ in range(3):
    assert (pedal_qualified(cp), aol_qualified(cp), aol_qualified(cp, marked_only=True)) == expected
