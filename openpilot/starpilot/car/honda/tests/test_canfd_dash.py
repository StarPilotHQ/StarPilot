"""Accord 11G dash content from modelV2: what CanfdDash hands the radar look-alikes, and when it falls back to idle."""
from types import SimpleNamespace

import numpy as np
import pytest

from opendbc.car.honda import lane_path
from openpilot.cereal import messaging
from openpilot.starpilot.car.honda import canfd_dash
from openpilot.starpilot.car.honda.canfd_dash import CanfdDash

NOW = 10_000_000_000
X = np.linspace(0.0, 192.0, 33)


def model_msg(log_ns=NOW, lateral=0.5, probs=(0.9, 0.9), lead=(40.0, 0.3, 18.0, 0.9), valid=True, bad_lane=False):
  msg = messaging.new_message('modelV2')
  msg.logMonoTime = log_ns
  msg.valid = valid
  model = msg.modelV2
  lines = model.init('laneLines', 4)
  for line, offset in zip(lines, (5.4, 1.8, -1.8, -5.4), strict=True):
    line.x = X.tolist()
    y = np.full(33, offset + lateral)
    if bad_lane:
      y[5] = np.nan
    line.y = y.tolist()
    line.z = [0.0] * 33
  model.laneLineProbs = [0.5, probs[0], probs[1], 0.5]
  if lead is not None:
    leads = model.init('leadsV3', 3)
    d, y, v, prob = lead
    for item in leads:
      item.x, item.y, item.v, item.prob = [d], [y], [v], prob
  return msg.as_reader()


def car_state(**overrides):
  values = {"canValid": True, "canTimeout": False, "vEgo": 20.0, "steerFaultPermanent": False, "accFaulted": False,
            "steerFaultTemporary": False}
  values.update(overrides)
  return SimpleNamespace(**values)


def car_control(lat=True, long=True, lead_visible=True):
  return SimpleNamespace(latActive=lat, longActive=long, hudControl=SimpleNamespace(leadVisible=lead_visible))


@pytest.fixture
def dash(monkeypatch):
  queue = []
  monkeypatch.setattr(canfd_dash.messaging, 'recv_one_or_none', lambda socket: queue.pop(0) if queue else None)
  d = CanfdDash(socket=object())
  d.queue = queue
  return d


def test_fresh_model_draws_the_canfd_lane_and_the_lead(dash):
  dash.queue.append(model_msg())
  content = dash.update(car_state(), car_control(), NOW + 50_000_000)
  assert content is not None and content.lane is not None
  # the CAN FD gain law (~30 raw/m near, 4.6-5x the radarless one), stock sign: offset = -lateral
  assert content.lane.offsets[0] == round(-lane_path.GAIN_CANFD[0] * 0.5)
  assert content.lane.offsets[0] != round(-lane_path.GAIN[0] * 0.5)
  assert content.lane.left_line and content.lane.right_line and content.lane.v_ego == 20.0
  assert lane_path.canfd_lane_length(content.lane) == min(23, round(6.74 + 0.862 * 20.0))
  assert content.lead.status and content.lead.dRel == 40.0 and content.lead.yRel == pytest.approx(0.3)
  assert content.lead.vRel == pytest.approx(-2.0)


@pytest.mark.parametrize("log_ns", (NOW - 300_000_000, NOW + 100_000_000))
def test_stale_or_future_model_falls_back_to_idle(dash, log_ns):
  dash.queue.append(model_msg(log_ns=log_ns))
  assert dash.update(car_state(), car_control(), NOW) is None


@pytest.mark.parametrize("state", ({"canValid": False}, {"canTimeout": True}, {"vEgo": float('nan')},
                                   {"steerFaultPermanent": True}, {"accFaulted": True}))
def test_invalid_car_state_falls_back_to_idle(dash, state):
  dash.queue.append(model_msg())
  assert dash.update(car_state(**state), car_control(), NOW) is None


def test_invalid_model_message_falls_back_to_idle(dash):
  dash.queue.append(model_msg(valid=False))
  assert dash.update(car_state(), car_control(), NOW) is None


def test_lane_only_while_steering_and_lead_only_while_acting_on_it(dash):
  dash.queue.append(model_msg())
  assert dash.update(car_state(), car_control(lat=False, long=False), NOW) is None
  # longitudinal only: the lead, no lane
  content = dash.update(car_state(), car_control(lat=False), NOW)
  assert content.lane is None and content.lead.status
  # lateral only (e.g. Always On Lateral): the lane, no lead
  content = dash.update(car_state(), car_control(long=False), NOW)
  assert content.lane is not None and not content.lead.status
  # the lead is not shown unless the HUD shows one
  content = dash.update(car_state(), car_control(lead_visible=False), NOW)
  assert content.lane is not None and not content.lead.status
  # a temporary steering fault drops the lane
  content = dash.update(car_state(steerFaultTemporary=True), car_control(), NOW)
  assert content.lane is None and content.lead.status


def test_unusable_lanes_or_leads_are_not_drawn(dash):
  dash.queue.append(model_msg(bad_lane=True, lead=(float('inf'), 0.0, 10.0, 0.9)))
  assert dash.update(car_state(), car_control(), NOW) is None
  # one confident line still draws, offset half a lane from it; none confident draws nothing
  dash.queue.append(model_msg(probs=(0.9, 0.01), lead=None))
  content = dash.update(car_state(), car_control(), NOW)
  assert content.lane.left_line and not content.lane.right_line
  dash.queue.append(model_msg(probs=(0.01, 0.01), lead=None))
  content = dash.update(car_state(), car_control(), NOW)
  assert content is None


def test_lane_is_refit_once_per_model_sample(dash, monkeypatch):
  calls = []
  fit = dash.fitter.update
  monkeypatch.setattr(dash.fitter, 'update', lambda *args, **kwargs: calls.append(1) or fit(*args, **kwargs))
  dash.queue.append(model_msg())
  for _ in range(5):
    dash.update(car_state(), car_control(), NOW)
  assert len(calls) == 1
  dash.queue.append(model_msg(lateral=-0.5))
  content = dash.update(car_state(), car_control(), NOW)
  assert len(calls) == 2 and content.lane.offsets[0] == round(lane_path.GAIN_CANFD[0] * 0.5)


@pytest.mark.parametrize("alpha", (False, True))
def test_startup_attaches_the_dash_source_only_to_the_long_profile(alpha):
  from opendbc.car import gen_empty_fingerprint
  from opendbc.car.honda.interface import CarInterface
  from opendbc.car.honda.values import CAR
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.starpilot.controller_extensions import configure_controller

  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  with OpenpilotPrefix():
    ci = CarInterface(CarInterface.get_params(CAR.HONDA_ACCORD_11G, fingerprint, [], alpha, False, False))
    configure_controller(ci, Params())
    if alpha:
      assert isinstance(ci.CC.canfd_radar.dash, CanfdDash)
    else:
      assert ci.CC.canfd_radar is None
