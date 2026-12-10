"""A stock Lane Keeping Aid intervention must not take the rack away from openpilot"""
import pytest
from opendbc.can.dbc import DBC
from opendbc.car import structs
from opendbc.car.volvo.tests.test_cma import CMA, interface, packet, sources
from opendbc.safety.tests.libsafety import libsafety_py

LCA, LCA_3, LCA_4, LCA_2 = 0x58, 0x57, 0x90, 0x69
# Set by openpilot's torque-authority envelope, not under test here
ENVELOPE = ('RIGHT_TORQUE_AUTHORITY', 'LEFT_TORQUE_AUTHORITY')
# Stock frame rates in 10 ms frames; anything not captured comes from the generated sources
EVERY = {LCA: 1, LCA_3: 1, LCA_4: 3, LCA_2: 2}

STOCK = {
  'polestar_idle': {LCA: bytes.fromhex('c8003800fbffbbf0'), LCA_3: bytes.fromhex('00fe45708a38e180')},
  'polestar_lka': {LCA: bytes.fromhex('c08c000017ff93f0'), LCA_3: bytes.fromhex('7f9583afc977c186')},
  # LKA_STATE/LKA_STATE_2 back at idle values, but the rack was still steering to LCA_STEER
  'polestar_lka_late': {LCA: bytes.fromhex('c08c000015c0c5f0'), LCA_3: bytes.fromhex('7ffe24516a18c180')},
  # An LKA_STATE 31 intervention: LCA's LKA_INACTIVE stays 7; LCA_3 LKA_INACTIVE and LCA_4 LKA_ACTIVE flip.
  # With only LCA_3 LKA_ACTIVE/LKA_MODE pinned, the rack still reported LKA (LCA_ENABLED_ECHO 5)
  's60_idle': {LCA: bytes.fromhex('c8003800fbc00cf0'), LCA_3: bytes.fromhex('00fee4880474c180'),
               LCA_4: bytes.fromhex('25ccff65fc8bdc6f'), LCA_2: bytes.fromhex('1808a10000b76a00')},
  's60_lka': {LCA: bytes.fromhex('c0003f7415fedef0'), LCA_3: bytes.fromhex('697f9a43ba2ff10c'),
              LCA_4: bytes.fromhex('255effecfe19736f'), LCA_2: bytes.fromhex('1847930000b54d00')},
}

# Fields openpilot always sets while steering
LCA_ENABLE = {'NEW_SIGNAL_1': 3, 'LCA_ENABLE_INV': 0, 'LANE_KEEP_ACTIVE_INV': 3, 'NEW_SIGNAL_6': 15}
LCA_3_ENABLE = {'LCA_ACCEPT_COMMANDS_RELATED': 15, 'LCA_ACCEPT_COMMANDS_INV': 0}
LCA_4_ENABLE = {'LCA_ENABLE': 3}
# The stock LKA mode fields, pinned to their idle/Pilot Assist values
PINNED = {
  LCA: {'LKA_INACTIVE': 7},
  LCA_3: {'LKA_ACTIVE': 0, 'LKA_MODE': 0, 'LKA_INACTIVE': 1},
  LCA_4: {'LKA_ACTIVE': 0},
}


def _decode(address, data):
  msg = next(m for m in DBC('volvo_mid_1').msgs.values() if m.address == address)
  values = {}
  for name, sig in msg.sigs.items():
    raw = sig.get_raw_value(data)
    if sig.is_signed and raw & (1 << (sig.size - 1)):
      raw -= 1 << sig.size
    values[name] = raw
  return values


def _pinned(address, data):
  return PINNED[address].items() <= _decode(address, data).items()


def _run(identity, stock, frames=40):
  """Returns the last frame openpilot sent per address, and the stock frame it was built from."""
  cp, ci = interface(identity)
  lib = libsafety_py.libsafety
  lib.set_alternative_experience(0)  # don't inherit another test's AOL marking
  assert lib.set_safety_hooks(cp.safetyConfigs[0].safetyModel.raw, cp.safetyConfigs[0].safetyParam) == 0
  lib.init_tests()
  cc = structs.CarControl.new_message()
  cc.actuators.steeringAngleDeg = 0
  sent, source, latest = {}, {}, {}
  for frame in range(frames):
    now = 1_000_000_000 + frame * 10_000_000
    incoming = [msg for msg in sources(identity, frame=frame) if msg[0] not in stock]
    incoming += [(addr, data, 0) for addr, data in stock.items() if frame % EVERY[addr] == 0]
    latest |= {msg[0]: msg[1] for msg in incoming if msg[2] == 0}
    lib.set_timer(frame * 10000)
    for msg in incoming:
      assert lib.safety_rx_hook(packet(msg))
    lib.safety_tick()
    lib.set_controls_allowed(True)
    ci.update([(now, incoming)])
    cc.latActive = frame >= 10
    _, output = ci.apply(cc.as_reader(), now)
    for msg in output:
      assert lib.safety_tx_hook(packet(msg)), (identity, frame, hex(msg[0]), msg[1].hex())
      sent[msg[0]], source[msg[0]] = _decode(msg[0], msg[1]), latest[msg[0]] if msg[0] in latest else None
  return sent, source


@pytest.mark.parametrize('case', STOCK)
@pytest.mark.parametrize('identity', CMA)
def test_stock_lka_mode_is_not_relayed_to_the_rack(identity, case):
  """The LKA mode fields go out at their idle/Pilot Assist values. Everything else, including the
  stock LCA_STEER angle, LCA_RATE_OF_CHANGE and LKA_STATE/LKA_STATE_2, is relayed as stock sent it."""
  sent, source = _run(identity, STOCK[case])

  expected_lca = _decode(LCA, source[LCA]) | LCA_ENABLE | PINNED[LCA]
  assert {k: v for k, v in sent[LCA].items() if k not in ENVELOPE} == {k: v for k, v in expected_lca.items() if k not in ENVELOPE}
  assert sent[LCA_3] == _decode(LCA_3, source[LCA_3]) | LCA_3_ENABLE | PINNED[LCA_3]
  assert sent[LCA_4] == _decode(LCA_4, source[LCA_4]) | LCA_4_ENABLE | PINNED[LCA_4]


@pytest.mark.parametrize('identity', CMA)
def test_lca_2_esc_state_is_still_relayed_during_stock_lka(identity):
  """ESC_ELIGIBLE also tracked the S60's LKA, but it is ESC state, so it is passed through rather than pinned."""
  stock = _decode(LCA_2, STOCK['s60_lka'][LCA_2])
  assert stock['ESC_ELIGIBLE'] == 1
  sent, _ = _run(identity, STOCK['s60_lka'])
  assert sent[LCA_2]['ESC_ELIGIBLE'] == 1
  ignored = ('PILOT_ASSIST_ENGAGED', 'CHECKSUM_2')
  assert {k: v for k, v in sent[LCA_2].items() if k not in ignored} == {k: v for k, v in stock.items() if k not in ignored}


def test_pins_match_stock_outside_an_intervention():
  """Idle stock frames already carry the pinned values, so pinning changes nothing until stock LKA fires."""
  for case in ('polestar_idle', 's60_idle'):
    assert all(_pinned(addr, data) for addr, data in STOCK[case].items() if addr in PINNED)
  for case in ('polestar_lka', 'polestar_lka_late'):
    assert not _pinned(LCA, STOCK[case][LCA]) and not _pinned(LCA_3, STOCK[case][LCA_3])
  # An LKA_STATE 31 intervention leaves LCA's LKA_INACTIVE alone; LCA_3 and LCA_4 carry it
  s60 = STOCK['s60_lka']
  assert _pinned(LCA, s60[LCA])
  assert not _pinned(LCA_3, s60[LCA_3]) and _decode(LCA_3, s60[LCA_3])['LKA_INACTIVE'] == 0
  assert not _pinned(LCA_4, s60[LCA_4])
