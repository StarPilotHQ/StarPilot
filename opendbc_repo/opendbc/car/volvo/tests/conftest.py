import pytest

from opendbc.car.volvo.values import CarControllerParams

PRODUCTION_CORE = CarControllerParams.C1_ALPHA_LONG_CORE


@pytest.fixture(autouse=True)
def c1_flag_matrix(request, monkeypatch):
  """Handoff 0.61 folded the validated C1 behaviour into Alpha Longitudinal (C1_ALPHA_LONG_CORE: always on with OP long). The
  closed-loop suite still drives every feature through its own flag file, so each one can be tested on and off in isolation:
  here the core is narrowed to nothing and the old flag files decide, exactly as before. Tests marked `production_core` run
  with the real core (test_c1_core.py: what the car actually runs)."""
  if request.node.get_closest_marker("production_core") is None:
    monkeypatch.setattr(CarControllerParams, "C1_ALPHA_LONG_CORE", frozenset())


@pytest.fixture
def op_resume_is_green(monkeypatch):
  """OP's own Resume in the takeover hold is the green light's (C1_GREEN_RESUME_FILE fresh): Resume Assist's needs the camera's
  lock (E4, handoff 0.62), which the takeover's standby camera never has, so the burst tests mark the request as green."""
  from opendbc.car.volvo.carcontroller import CarController
  monkeypatch.setattr(CarController, "_c1_green_request", staticmethod(lambda: True))


def pytest_configure(config):
  config.addinivalue_line("markers", "production_core: run with the real C1_ALPHA_LONG_CORE (no flag-matrix narrowing)")
