from contextlib import ExitStack

import pytest

from opendbc.car.gm.tests.test_bolt_volt_configurations import ordinary_params
from opendbc.car.gm.values import CAR
from openpilot.cereal import messaging
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.selfdrive.selfdrived.events import EventName
from openpilot.starpilot.aol.tests import test_ioniq_availability as fixture
from openpilot.starpilot.aol.wire import encode_intent


@pytest.mark.parametrize('fault', ['none', 'rx', 'denial', 'timeout'])
def test_camera_acc_bolt_source_pause_with_neutral_panda(fault):
  with OpenpilotPrefix(), ExitStack() as cleanup:
    case = fixture.IoniqAvailabilityTests(methodName='runTest')
    cleanup.callback(case.doCleanups)
    cp = ordinary_params(CAR.CHEVROLET_BOLT_ACC_2022_2023, alpha=True)
    sd, _, drive = case._authority_callers(False, cp=cp, genuine_events=True)
    assert cp.safetyConfigs[0].safetyParam == 7
    for tick in range(5):
      axis, _, command = drive(tick, gas=True, native_request_long=False)
    assert axis.lateralActive and command.latActive and not command.longActive
    accepted = sd.aol_last_intent
    held = messaging.new_message('aolIntentWire', 0, valid=True, logMonoTime=accepted.carStateLogMonoTime)
    held.aolIntentWire = encode_intent(accepted)
    paused, _, command = drive(8, offset_ns=6_786_000, timeout=True, intent_message=held,
                               gas=True, native_request_long=False)
    assert str(paused.faultReason) == 'availabilityPause'
    assert not command.latActive and not command.longActive
    paused, _, command = drive(25 if fault == 'timeout' else 11, offset_ns=3_550_000,
                               timeout=True, intent_message=held, gas=True, native_request_lat=fault == 'denial',
                               allowed=False, native_request_long=False, panda_fault=fault == 'rx')
    assert not paused.lateralActive and not paused.longitudinalActive
    assert not command.latActive and not command.longActive
    assert (EventName.controlsMismatch in sd.events.names) == (fault != 'none')
    if fault == 'none':
      assert str(paused.faultReason) == 'availabilityPause'
      assert not paused.nativeAcknowledged
      assert not sd.aol_authority_lost
      axis, _, command = drive(13, gas=True, native_request_long=False)
      assert axis.lateralActive and command.latActive and not command.longActive
