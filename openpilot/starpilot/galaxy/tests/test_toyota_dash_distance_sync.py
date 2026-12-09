from types import SimpleNamespace
from unittest.mock import patch

import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, DBC
from openpilot.cereal import log, messaging
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.events import Events
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.starpilot.aol.tests.test_toyota_secoc import TEST_KEY, parsed_state, secoc_params
from openpilot.starpilot.car.toyota.gap_personality import KEY, enabled, observed_gap
from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsGateway


@pytest.mark.parametrize('candidate', (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_YARIS, CAR.TOYOTA_SIENNA_4TH_GEN))
def test_galaxy_vehicle_toggle_defaults_off_and_applies_to_secoc_long(tmp_path, candidate):
  params = Params(str(tmp_path))
  cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], True, False, False)
  assert cp.openpilotLongitudinalControl
  parked = True
  class Context:
    def sample(self) -> AuthorityContext:
      return AuthorityContext(parked, cp, b'vehicle')

  gateway = SettingsGateway(params, Context(), clock=lambda: 10)

  def rows():
    page = gateway.page('vehicle', 'session', b'generation')
    return page, [(i, row) for i, row in enumerate(page['rows']) if row['id'] == KEY]

  assert not enabled(cp, params)
  for value in ('On', 'Off', 'On'):
    page, result = rows()
    (index, row), = result
    assert row['available'] and row['value'] != value
    intent = gateway.preview(page['view'], index, 0, 'session', b'generation', value=value)
    assert gateway.confirm(intent['intent'], 'session', b'generation')
    assert enabled(cp, params) == (value == 'On')

  parked = False
  assert not rows()[1][0][1]['available']
  cp.openpilotLongitudinalControl = False
  assert not rows()[1] and not enabled(cp, params)


@pytest.mark.parametrize('candidate', (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_YARIS, CAR.TOYOTA_SIENNA_4TH_GEN))
def test_pcm_gap_signal_is_validated_before_personality_consumes_it(candidate, tmp_path):
  cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], True, False, False)
  ci = CarInterface(cp)
  parser = ci.can_parsers[Bus.pt]
  ci.CS.update(ci.can_parsers)  # Arm the optional PCM parser as on the first Card cycle.

  packer = CANPacker(DBC[candidate][Bus.pt])
  cs = structs.CarState(canValid=True)
  cs.cruiseState.available = True
  now = 10_000_000_000
  sd = SelfdriveD.__new__(SelfdriveD)
  sd.params = Params(str(tmp_path))
  sd.events = Events()
  sd.personality = 0
  sd.toyota_dashboard_personality = None
  sd.aol_car_state_log_ns = now
  sm = messaging.SubMaster(['starpilotCarState'])
  sd.sm = sm

  for count, (raw, expected, notice) in enumerate(((1, 2, False), (2, 1, True), (3, 0, True), (0, 0, False), (1, 2, True))):
    stamp = now + count * 100_000_000
    frame = packer.make_can_msg('PCM_CRUISE_2', 0, {'PCM_FOLLOW_DISTANCE': raw})
    parser.update([(stamp, [frame])])
    ci.CS.pcm_follow_distance = parser.vl['PCM_CRUISE_2']['PCM_FOLLOW_DISTANCE']
    gap = observed_gap(ci, cs)
    assert gap == raw
    sample = messaging.new_message('starpilotCarState', valid=True, logMonoTime=stamp)
    sample.starpilotCarState.sourceCarStateMonoTime = stamp
    sample.starpilotCarState.toyotaDashGap = gap
    sm.update_msgs(stamp / 1e9, [sample.as_reader()])
    sd.aol_car_state_log_ns = stamp
    sd.events.clear()
    with patch('openpilot.selfdrive.selfdrived.selfdrived.time.monotonic_ns', return_value=stamp):
      sd.update_toyota_dash_personality()
    assert sd.personality == expected
    assert (log.OnroadEvent.EventName.personalityChanged in sd.events.names) == notice
  parser.update([(stamp + 350_000_000, [])])
  assert not observed_gap(ci, cs)


@pytest.mark.parametrize('candidate', (CAR.TOYOTA_RAV4_PRIME, CAR.TOYOTA_YARIS, CAR.TOYOTA_SIENNA_4TH_GEN))
def test_dash_sync_stops_only_the_outgoing_gap_command(candidate):
  def send(sync):
    cp = secoc_params(candidate, alpha=True)
    ci = CarInterface(cp)
    ci.CC.secoc_key = bytes.fromhex(TEST_KEY)
    ci.CC.sync_dashboard_gap = sync
    state, _ = parsed_state(ci, cruise=True)
    assert state.cruiseState.enabled
    cc = structs.CarControl(enabled=True, longActive=True)
    cc.hudControl.leadDistanceBars = 2
    cc.actuators.accel = .2
    _, frames = ci.apply(cc.as_reader(), 2_000_000_000)
    return {address: data for address, data, bus in frames if bus == 0}

  baseline, sync = send(False), send(True)
  assert baseline.keys() == sync.keys()
  assert 0x183 in sync and 0x343 in sync
  assert baseline[0x343][2] ^ sync[0x343][2] == 0x10
  for address in sync:
    if address == 0x343:
      assert baseline[address][:2] == sync[address][:2] and baseline[address][3:-1] == sync[address][3:-1]
    else:
      assert baseline[address] == sync[address]
