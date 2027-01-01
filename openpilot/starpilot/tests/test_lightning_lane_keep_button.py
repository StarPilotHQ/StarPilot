import pytest

from opendbc.car.ford.values import CAR
from openpilot.starpilot.aol.intent import read_settings
from openpilot.starpilot.car.ford.aol import FordCardIntent
from openpilot.starpilot.tests.ford_lifecycle_helpers import ford_joined as ford_joined, run_actual_producer

OFF, CRUISE, STANDBY, GAS = {'main_off': True}, {'engaged': True}, {}, {'engaged': True, 'fault': 'gas'}


@pytest.fixture
def drive(ford_joined, monkeypatch):
  monkeypatch.ford_main_off_warmup = True

  def setup(host, sd, controls, local):
    host.params.put('LKASButtonControl', 9, block=True)
    host.params.put('MainCruiseButtonControl', 10, block=True)
    host.aol_settings = sd.aol_settings = read_settings(host.params)
    host.aol_card_intent = FordCardIntent(host.CP, host.aol_settings)

  def play(script):
    def run(step, host, sd, joined):
      def hold(ticks, **state):
        rows = []
        for _ in range(ticks):
          _, _, selfdrive, command = step(availability_transition=True, **state)
          assert 'controlsMismatch' not in selfdrive.alertType
          rows.append((command.latActive, command.longActive))
        return rows

      def press(**state):
        hold(12, lka=True, **state)
        return hold(20, **state)[-1]

      hold(20, **OFF)
      script(hold, press)
    monkeypatch.ford_probe_setup, monkeypatch.ford_probe_run = setup, run
    run_actual_producer(ford_joined, monkeypatch, scenario='bluepilot-pause')
  return play


lightning = pytest.mark.parametrize('identity,alpha,hands_free', [((CAR.FORD_F_150_LIGHTNING_MK1, 2), True, True)])


@lightning
def test_lane_keep_toggles_steering_with_cruise_off(drive):
  def script(hold, press):
    assert press(**OFF) == (True, False)
    for pedal in ({'brake': True}, {'fault': 'gas'}):
      assert set(hold(40, **OFF, **pedal)) == {(True, False)}
    assert press(**OFF) == (False, False)
    assert set(hold(40, **OFF)) == {(False, False)}
    assert press(**OFF) == (True, False)
  drive(script)


@lightning
def test_steering_stays_on_when_cruise_is_set_and_ends_when_cruise_is_turned_off(drive):
  def script(hold, press):
    press(**OFF)
    rows = hold(60, **CRUISE)
    assert all(lat for lat, _ in rows) and rows[-1] == (True, True)
    assert all(lat for lat, _ in hold(40, brake=True) + hold(30, **STANDBY))
    assert hold(30, **OFF)[-1] == (False, False)
    assert press(**OFF) == (True, False)
    assert hold(60, **CRUISE)[-1] == (True, True)
    assert hold(30, **OFF)[-1] == (False, False)
    assert hold(60, **CRUISE)[-1] == (True, True)
  drive(script)


@lightning
def test_lane_keep_presses_with_gas_held_survive_braking(drive):
  def script(hold, press):
    hold(40, fault='gas', **OFF)
    assert hold(40, **GAS)[-1] == (True, False)
    assert press(**GAS) == (False, False)
    assert press(**GAS) == (True, False)
    assert all(lat for lat, _ in hold(40, brake=True) + hold(30, **STANDBY))
  drive(script)


@pytest.mark.parametrize('identity,alpha,hands_free', [((CAR.FORD_MUSTANG_MACH_E_MK1, 2), True, True)])
def test_other_fords_keep_lane_keep_tied_to_cruise(drive):
  def script(hold, press):
    assert press(**OFF) == (False, False)
    hold(40, **STANDBY)
    assert hold(20, **STANDBY)[-1] == (True, False)
    assert hold(30, **OFF)[-1] == (False, False)
  drive(script)
