from dataclasses import replace
from types import SimpleNamespace

import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.toyota import pedal
from opendbc.car.toyota.interface import CarInterface, apply_toyota_auto_hold
from opendbc.car.toyota.values import CAR, DBC
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.controls.lib.longcontrol import LongControl
from openpilot.starpilot.car.toyota.tests.test_rav4h_caller_native import decode, firmware, physical
from openpilot.starpilot.longitudinal.extension import LongitudinalContext
from openpilot.starpilot.longitudinal.inputs import LongitudinalInputs
from openpilot.starpilot.longitudinal.toyota_output_policy import Lead

@pytest.fixture
def cp():
  fp = gen_empty_fingerprint()
  fp[0].update({0x2FF: 4, 0x201: 6})
  cp = CarInterface.get_params(CAR.TOYOTA_RAV4, fp, firmware(CAR.TOYOTA_RAV4), False, False, False)
  cp.alternativeExperience = 32
  assert apply_toyota_auto_hold(cp, True)
  assert cp.flags == 0x61000 and cp.alternativeExperience == 160
  assert cp.safetyConfigs[0].safetyParam == 0xB549 and not cp.autoResumeSng
  return cp


def stop():
  cs = structs.CarState(standstill=True, canValid=True, gearShifter='drive')
  cs.cruiseState.enabled = cs.cruiseState.available = cs.cruiseState.standstill = True
  return cs


@pytest.mark.parametrize('lead', (None, Lead(True, 8.3, 1.0, 1.2, 0.0)))
def test_plan_release_while_pcm_is_latched_drives_existing_pedal(cp, lead):
  ci = CarInterface(cp)
  cs = stop()
  ci.CS.out = cs.as_reader()
  ci.CS.pedal_ready = True
  ci.CC.advert_filter_input = ci.CC.pedal_input = SimpleNamespace(update=lambda now: True)
  owner = LongControl(cp)
  cc = structs.CarControl(enabled=True, longActive=True)
  context = LongitudinalContext(leads=() if lead is None else (lead,), toyota_brake_release=True)
  for frame in range(250):
    cc.actuators.accel = float(owner.update(True, cs, -.2, True, (-3.5, 2.0), context=context))
    _, frames = ci.apply(cc.as_reader(), 1_000_000_000 + frame * 10_000_000)
    assert not any(data[4] & 0x80 for address, data, _ in frames if address == 0x200)

  cc.cruiseControl.resume = True
  assert log.OnroadEvent.EventName.resumeRequired in CarEvents(cp).update(cs, cs, cc).names
  released = pedal_sent = False
  for frame in range(250, 335):
    cc.actuators.accel = float(owner.update(True, cs, .54, False, (-3.5, 2.0), context=context))
    cc.actuators.longControlState = owner.long_control_state
    _, frames = ci.apply(cc.as_reader(), 1_000_000_000 + frame * 10_000_000)
    for message in frames:
      address, data, bus = message
      if address == 0x343:
        acc = decode(cp, (address, data, bus), 'ACC_CONTROL')
        released |= acc['ACCEL_CMD'] > 0 and bool(acc['RELEASE_STANDSTILL'])
      if address == 0x200 and data[4] & 0x80:
        assert data[-1] == pedal.checksum(data)
        pedal_sent = True
  assert released and pedal_sent
  assert log.OnroadEvent.EventName.resumeRequired not in CarEvents(cp).update(cs, cs, cc).names


@pytest.mark.parametrize('blocker', ('stale', 'stop', 'force', 'brakePressed', 'gasPressed', 'canTimeout', 'stockAeb',
                                    'accFaulted', 'doorOpen', 'seatbeltUnlatched', 'steerFaultTemporary', 'inactive', 'stock', 'cruise_off'))
def test_standstill_resume_stays_neutral_when_blocked(cp, blocker):
  cs = stop()
  if blocker == 'stock':
    pedal.prepare_stock(cp)
  if blocker == 'cruise_off':
    cs.cruiseState.enabled = False
  elif blocker in ('brakePressed', 'gasPressed', 'canTimeout', 'stockAeb', 'accFaulted',
                   'doorOpen', 'seatbeltUnlatched', 'steerFaultTemporary'):
    setattr(cs, blocker, True)
  owner = LongControl(cp)
  context = LongitudinalContext(toyota_brake_release=blocker != 'stale', force_stop_braking=blocker == 'force')
  assert owner.update(blocker != 'inactive', cs, .54, blocker == 'stop', (-3.5, 2.0), context=context) <= 0


def test_resume_context_requires_fresh_plan_and_throttle_permission(cp, monkeypatch, tmp_path):
  plan = SimpleNamespace(allowThrottle=True, fcw=False)
  state = stop()
  sm = {'carState': state, 'longitudinalPlan': plan}
  inputs = LongitudinalInputs(cp, Params(str(tmp_path)), lambda: sm)
  monkeypatch.setattr(inputs, 'resume_sources_current', lambda: True)
  context = inputs.context(True)
  assert context == replace(LongitudinalContext(), toyota_brake_release=True)
  plan.fcw = True
  assert not inputs.context(True).toyota_brake_release
  plan.fcw = False
  plan.allowThrottle = False
  assert not inputs.context(True).toyota_brake_release
  plan.allowThrottle = True
  monkeypatch.setattr(inputs, 'resume_sources_current', lambda: False)
  assert not inputs.context(True).toyota_brake_release



@pytest.mark.parametrize('stopped', (True, False))
def test_pedal_driver_input_is_independent_of_pcm_gas_feedback(cp, stopped):
  ci = CarInterface(cp)
  packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])

  for counter, (gas1, gas2, pcm_gas, sensor_fault, expected_gas) in enumerate((
    (479, 978, False, False, False),
    (494, 989, True, False, False),   # PCM sees the interceptor output at driver-pedal idle.
    (560, 1060, False, False, True), # Real pedal input can precede PCM feedback.
    (494, 989, True, True, True),    # An invalid interceptor must not replace PCM feedback.
  )):
    frames = physical(packer, cruise=True, gas=pcm_gas, stopped=stopped, sdsu=None)
    frames.append((0x2FF, bytes(4), 0))
    address, data, bus = packer.make_can_msg('GAS_SENSOR', 0, {
      'INTERCEPTOR_GAS': gas1, 'INTERCEPTOR_GAS2': gas2,
      'COUNTER_PEDAL': counter, 'STATE': int(sensor_fault),
    })
    frames.append((address, data[:-1] + bytes((pedal.checksum(data),)), bus))
    cs = ci.update([(1_000_000_000 + counter * 20_000_000, frames)])
    assert ci.CS.pedal_ready is not sensor_fault
    assert cs.gasPressed == expected_gas
    assert not sensor_fault or cs.accFaulted
