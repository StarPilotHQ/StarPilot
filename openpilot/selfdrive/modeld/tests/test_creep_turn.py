import ast
import math
from pathlib import Path

import pytest

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.drive_helpers import smooth_value
from openpilot.starpilot.lateral.model_turn_assist import _plan_circle_curvature


@pytest.fixture
def correction():
  path = Path(__file__).resolve().parents[1] / "modeld.py"
  function = next(node for node in ast.parse(path.read_text()).body
                  if isinstance(node, ast.FunctionDef) and node.name == "creep_turn_correction")
  namespace = {"math": math, "MIN_LAT_CONTROL_SPEED": .3, "smooth_value": smooth_value,
               "_plan_circle_curvature": _plan_circle_curvature}
  exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
  return namespace["creep_turn_correction"]


def scene(direction=1):
  model = log.ModelDataV2.new_message()
  model.action.desiredCurvature = .01
  xs = [0., .5, 1., 1.5, 2.]
  model.position.x = xs
  model.position.y = [direction * .04 * x**2 for x in xs]
  return model


def test_sustained_turn_builds_bounded_correction(correction):
  model = scene()
  first, state = correction(model, 1., 0.)
  assert 0 < first <= .0006
  previous = first
  for _ in range(40):
    amount, state = correction(model, 1., state)
    assert previous <= amount <= .016
    previous = amount
  assert amount > .01

  for _ in range(25):
    amount, state = correction(scene(0), 1., state)
    assert 0 <= amount <= previous
    previous = amount
  assert amount < .00003


@pytest.mark.parametrize(("direction", "speed"), [(1, .3), (1, 2.5), (-1, 1.), (math.nan, 1.)])
def test_turn_correction_clears_without_compatible_evidence(correction, direction, speed):
  assert correction(scene(direction), speed, .01) == (0., 0.)


@pytest.mark.parametrize("direction", [-1, 1])
def test_pull_away_builds_only_on_confirmed_turn(correction, direction):
  model = scene(direction)
  model.action.desiredCurvature = direction * .005
  prior = direction * .002
  baseline = correction(model, 1., prior)
  faster, state = correction(model, 1., prior, departure_from=direction * .004)
  assert abs(baseline[0]) < abs(faster) <= abs(prior) + .0012
  assert state == faster
  for previous in (0., -direction * .004, direction * .006):
    assert correction(model, 1., prior, departure_from=previous) == baseline
  model.action.shouldStop = True
  assert correction(model, 1., prior, departure_from=direction * .004) == baseline


def test_departure_does_not_amplify_alternating_requests(correction):
  state = 0.
  for i in range(60):
    direction = (-1) ** i
    model = scene(direction)
    model.action.desiredCurvature = direction * .005
    baseline = correction(model, 1., state)
    amount, state = correction(model, 1., state, departure_from=-direction * .005)
    assert (amount, state) == baseline
    assert abs(amount) <= .0006
