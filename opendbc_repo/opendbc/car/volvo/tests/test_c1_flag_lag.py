# Handoff 0.59/0.60: carlog volvo_c1_flag_lag, OP's hydraulic flag -> the first BrakePress0 > 0 on every OP stop (logging only;
# the brake module's bite lag, 0.97-3.77 s on the V40). The byte-5 pre-fill that came with it was refuted on route 9f and removed.
import pytest

from opendbc.car import DT_CTRL
from opendbc.car.volvo.values import CarControllerParams
from opendbc.car.volvo.tests.test_c1_long import FSM2, FSM4, FSM4_ACTIVE, Tko, lib, logs_of

CCP = CarControllerParams
KPH = 1 / 3.6
FLAGS = (CCP.C1_OP_STOP_BRAKE_FLAG, CCP.C1_OP_FULLSTOP_FLAG, CCP.C1_OP_BRAKE_FLAG, CCP.C1_OP_TAKEOVER_FLAG)


@pytest.fixture
def flags(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in FLAGS)


def approach(tko, pressure_after_s=None, pre_s=1.5, brake_s=1.5, v0=35.):
  """OP's solo stop at ~v0 km/h: coasting with the stop signal (onset ~0.73) for pre_s, then stopDecel 1.3 (OP's flag) for
  brake_s; BrakePress0 20 from pressure_after_s after the flag. Returns OP's byte 5 to the car per frame."""
  for _ in range(100):
    tko.step(v=v0)
  v, t_flag, n, b5 = v0 * KPH, None, 0, []
  for i in range(int((pre_s + brake_s) / DT_CTRL)):
    late = i * DT_CTRL >= pre_s
    p0 = 20 if t_flag is not None and pressure_after_s is not None and (n - t_flag) * DT_CTRL >= pressure_after_s else 0
    out = tko.step(v=v, accel=-1.3 if late else -0.3, stop_braking=True, stop_decel=1.3 if late else 0.7, a_ego=-0.4,
                   brake_pressure=p0)
    flag = bool(out[FSM2][2] & 0x20)
    if flag and t_flag is None:
      t_flag = n
    b5.append((t_flag is not None, out[FSM4][5]))
    v -= (1.0 if flag else 0.4) * DT_CTRL
    n += 1
  assert lib.get_controls_allowed() and t_flag is not None
  return b5


def test_lag_logged_on_an_op_stop(flags, monkeypatch):
  logs = logs_of(monkeypatch)
  approach(Tko(), pressure_after_s=0.4)
  lag = [m for m in logs if "volvo_c1_flag_lag" in m]
  assert len(lag) == 1 and "after 0.40 s" in lag[0] and "BrakePress0 20" in lag[0], lag


def test_lag_logged_when_no_pressure_comes(flags, monkeypatch):
  logs = logs_of(monkeypatch)
  approach(Tko(), brake_s=CCP.C1_FLAG_LAG_MAX_S + 0.5)
  assert any("volvo_c1_flag_lag" in m and "no BrakePress0 (timeout)" in m for m in logs)


def test_byte5_is_the_camera_s_then_speed_minus_15(flags):
  # the pre-fill is gone: the camera's byte 5 before OP's flag, OP's speed - 15 from it (12-18 here), never the pre-fill's 2
  b5 = approach(Tko(), pressure_after_s=0.4)
  assert all(v == FSM4_ACTIVE[5] for flagged, v in b5 if not flagged)
  assert min(v for flagged, v in b5 if flagged) >= 10
