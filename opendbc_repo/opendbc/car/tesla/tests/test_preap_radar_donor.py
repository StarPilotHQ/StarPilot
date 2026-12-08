"""Host radar config stream (0x560) and the read-only F190 reader, each checked against the real panda safety mode.

The VINs are synthetic: each contains I, O and Q, which no real VIN may contain.
"""
import pytest

from opendbc.car.can_definitions import CanData
from opendbc.car.tesla.preap.radar_donor import (OPEN_HOLD_FRAMES, LOST_FRAMES, RADAR_VIN_ADDR, Link, LinkInput, RadarDonorStream,
                                                 create_radar_vin_msg, gateway_echo, normalize_radar_donor_vin)
from opendbc.car.tesla.preap.radar_donor_vin import (FLOW_CONTROL, RADAR_UDS_BUS, RADAR_UDS_RX, RADAR_UDS_TX, RadarDonorVinFailure,
                                                     RadarDonorVinReader, RadarDonorVinState)
from opendbc.safety.tests.libsafety import libsafety_py

DONOR = "TESTQQQ4OIQ000001"
KEY = (39, 18)
OK = LinkInput(safety_ok=True, safety_key=KEY, uptime=10, new_sample=True)
HELD = LinkInput(safety_ok=True, safety_key=KEY, uptime=10)


def safety(param=18):
  lib = libsafety_py.libsafety
  lib.init_tests()
  lib.set_alternative_experience(32)
  lib.set_safety_hooks(39, param)
  lib.set_timer(1_000_000)
  lib.reset_recorded_can()
  return lib


def tx(lib, frame):
  address, dat, bus = frame
  return bool(lib.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, dat)))


def recorded(lib):
  out = []
  for index in range(lib.get_recorded_can_count()):
    packet = libsafety_py.new_CANPacket()
    assert lib.get_recorded_can(index, packet)
    out.append((packet[0].addr, bytes(packet[0].data[0:8])))
  return out


class TestRecords:
  def test_normalize(self):
    assert normalize_radar_donor_vin(DONOR.lower()) == DONOR
    assert normalize_radar_donor_vin("TESTQQQ4-OIQ 000001") == DONOR
    assert normalize_radar_donor_vin(DONOR.encode()) == DONOR
    for bad in (None, "", DONOR[:16], DONOR + "1", b"\xff" * 17):
      assert normalize_radar_donor_vin(bad) == ""

  def test_layout(self):
    assert create_radar_vin_msg(0, DONOR, True, 2, 4) == CanData(RADAR_VIN_ADDR, bytes((0, 1, 1 | 4 | 32, 0, 0)) + b"TES", 0)
    assert create_radar_vin_msg(1, DONOR, True, 0, 0).dat == b"\x01" + DONOR[3:10].encode()
    assert create_radar_vin_msg(2, DONOR, True, 0, 0).dat == b"\x02" + DONOR[10:].encode()
    assert create_radar_vin_msg(0, "", False, 0, 0).dat == bytes((0, 1, 0, 0, 0)) + b"   "
    assert create_radar_vin_msg(2, "", True, 0, 0).dat == b"\x02" + b" " * 7

  @pytest.mark.parametrize("args", [(3, DONOR, True, 0, 0), (0, DONOR, True, 3, 0), (0, DONOR, True, 0, 5), (0, "short", True, 0, 0),
                                    (0, DONOR.lower(), True, 0, 0)])
  def test_refuses_what_the_panda_would_ignore(self, args):
    with pytest.raises(ValueError):
      create_radar_vin_msg(*args)

  @pytest.mark.parametrize("position,epas", [(0, 0), (1, 3), (2, 4)])
  def test_panda_applies_the_records(self, position, epas):
    lib = safety()
    for record in range(3):
      assert not tx(lib, create_radar_vin_msg(record, DONOR, True, position, epas)), "0x560 is consumed, never sent"
    lib.reset_recorded_can()
    lib.safety_rx_hook(libsafety_py.make_CANPacket(0x405, 0, b"\x11" + bytes(7)))
    assert recorded(lib) == [(0x2B9, b"\x11" + DONOR[3:10].encode())]
    lib.reset_recorded_can()
    lib.safety_rx_hook(libsafety_py.make_CANPacket(0x398, 0, bytes(8)))
    (address, dat), = recorded(lib)
    assert address == 0x2A9 and dat[0] & 8 and (dat[4] >> 4) & 3 == position and (dat[5] >> 4) & 7 == epas


def steps(stream, count, link=HELD, engaged=False, in_park=True, start=1):
  sent = []
  for frame in range(start, start + count):
    sent += stream.update(frame, engaged, link, in_park)
  return sent


class TestStream:
  def test_waits_for_the_panda_then_cycles_records_at_10hz(self):
    stream = RadarDonorStream(1, 2, DONOR)
    assert steps(stream, 50, link=None) == []
    assert stream.state == Link.WAIT_SAFETY
    assert steps(stream, 50, link=LinkInput(safety_ok=False, safety_key=(19, 0), uptime=5, new_sample=True)) == []
    assert stream.update(10, False, OK, True) == [create_radar_vin_msg(0, DONOR, True, 1, 2)]
    sent = steps(stream, 59, start=11)
    assert [m.dat[0] for m in sent] == [1, 2, 0, 1, 2]
    assert stream.sent == 6

  def test_feeding_the_real_panda_opens_the_gateway(self):
    lib = safety()
    stream = RadarDonorStream(0, 0, "")
    stream.update(10, False, OK, True)
    for frame in steps(stream, 30, start=11) + [create_radar_vin_msg(0, "", True, 0, 0)]:
      assert not tx(lib, frame)
    lib.reset_recorded_can()
    lib.safety_rx_hook(libsafety_py.make_CANPacket(0x145, 0, bytes(8)))
    assert recorded(lib) == [(0x149, bytes(8))]

  def test_never_sends_while_engaged_or_allowed(self):
    stream = RadarDonorStream(0, 0)
    stream.update(0, False, OK, True)
    assert steps(stream, 100, engaged=True) == []
    assert steps(stream, 100, link=LinkInput(safety_ok=True, safety_key=KEY, uptime=10, controls_allowed=True)) == []
    assert steps(stream, 100) != []

  def test_stops_once_the_gateway_is_open_and_rearms_when_it_goes(self):
    stream = RadarDonorStream(0, 0)
    stream.update(0, False, OK, True)
    echo = LinkInput(safety_ok=True, safety_key=KEY, uptime=10, gtw_echo=True)
    stream.update(1, False, echo, True)
    assert stream.state == Link.OPEN
    assert steps(stream, OPEN_HOLD_FRAMES - 1, link=echo, start=2) == []
    assert steps(stream, LOST_FRAMES, start=100) == []
    allowed = LinkInput(safety_ok=True, safety_key=KEY, uptime=10, controls_allowed=True)
    assert steps(stream, 50, link=allowed, start=200) == [] and stream.state == Link.OPEN, "no re-arm while engaged"
    rearms = stream.rearms
    assert steps(stream, 20, start=300) != []
    assert stream.rearms == rearms + 1 and stream.state == Link.STREAM

  @pytest.mark.parametrize("event", ["param", "reboot", "heartbeat"])
  def test_rearms_on_a_panda_reinit(self, event):
    stream = RadarDonorStream(0, 0)
    stream.update(0, False, OK, True)
    stream.update(1, False, LinkInput(safety_ok=True, safety_key=KEY, uptime=10, gtw_echo=True), True)
    assert stream.state == Link.OPEN
    link = {"param": LinkInput(safety_ok=True, safety_key=(39, 19), uptime=11, new_sample=True),
            "reboot": LinkInput(safety_ok=True, safety_key=KEY, uptime=2, new_sample=True),
            "heartbeat": LinkInput(safety_ok=True, safety_key=KEY, uptime=11, heartbeat_lost=True, new_sample=True)}[event]
    assert stream.update(10, False, link, False) != []

  def test_other_mode_stops_at_once(self):
    stream = RadarDonorStream(0, 0)
    stream.update(0, False, OK, True)
    assert stream.update(10, False, LinkInput(safety_ok=False, safety_key=(19, 0), uptime=11, new_sample=True), True) == []
    assert stream.state == Link.WAIT_SAFETY

  def test_inherited_config_is_held_outside_park(self):
    stream = RadarDonorStream(0, 0)
    assert stream.update(10, False, OK, False) == [] and stream.inherited
    assert steps(stream, 100, in_park=False) == []
    assert steps(stream, 20, in_park=True, start=200) != []
    stream = RadarDonorStream(0, 0)
    stream.update(10, False, OK, False)
    assert stream.update(20, False, LinkInput(safety_ok=True, safety_key=KEY, uptime=1, new_sample=True), False) != []

  def test_first_sample_in_another_mode_is_not_inherited(self):
    stream = RadarDonorStream(0, 0)
    stream.update(1, False, LinkInput(safety_ok=False, safety_key=(19, 0), uptime=1, new_sample=True), False)
    assert stream.update(10, False, LinkInput(safety_ok=True, safety_key=KEY, uptime=2, new_sample=True), False) != []

  @pytest.mark.parametrize("args", [(3, 0, ""), (0, 5, ""), (0, 0, "TESTQQQ"), (0, 0, DONOR.lower())])
  def test_refuses_invalid_settings(self, args):
    with pytest.raises(ValueError):
      RadarDonorStream(*args)

  def test_repr_holds_no_vin(self):
    assert DONOR not in repr(RadarDonorStream(0, 0, DONOR))

  def test_gateway_echo(self):
    assert gateway_echo([(0, [(0x2A9, b"", 129)])])
    assert not gateway_echo([(0, [(0x2A9, b"", 1), (0x560, b"", 0xC0), (0x123, b"", 129)])])
    assert not gateway_echo([])


def rx(payload: bytes) -> CanData:
  return CanData(RADAR_UDS_RX, (bytes([len(payload)]) + payload).ljust(8, b"\x00"), RADAR_UDS_BUS)


def first_frame(payload: bytes) -> CanData:
  return CanData(RADAR_UDS_RX, (bytes([0x10 | (len(payload) >> 8), len(payload) & 0xFF]) + payload[:6]).ljust(8, b"\x00"), RADAR_UDS_BUS)


def consecutive(sequence: int, data: bytes) -> CanData:
  return CanData(RADAR_UDS_RX, bytes([0x20 | sequence]) + data.ljust(7, b"\x00"), RADAR_UDS_BUS)


def drive_to_read(reader, now, sends):
  replies = {RadarDonorVinState.TESTER_PRESENT: b"\x7e\x00", RadarDonorVinState.DEFAULT_SESSION: b"\x50\x01",
             RadarDonorVinState.EXTENDED_SESSION: b"\x50\x03", RadarDonorVinState.READINESS: b"\x7e\x00"}
  while reader.state in replies:
    output = reader.update([], now)
    assert output.can_sends
    sends += output.can_sends
    now += 0.01
    output = reader.update([rx(replies[reader.state])], now)
    now += 0.01
    assert output.failure is None
  assert reader.state == RadarDonorVinState.READ_F190
  return now


class TestReader:
  def test_full_read_and_every_frame_passes_the_panda_allow_list(self):
    reader, sends, now = RadarDonorVinReader(), [], 0.0
    reader.start(now)
    now = drive_to_read(reader, now, sends)
    output = reader.update([], now)
    sends += output.can_sends
    assert output.can_sends[0].dat[:4] == b"\x03\x22\xf1\x90"
    payload = b"\x62\xf1\x90" + DONOR.encode()
    first = reader.update([first_frame(payload)], now + 0.01)
    assert first.can_sends == (CanData(RADAR_UDS_TX, FLOW_CONTROL, RADAR_UDS_BUS),)
    sends += first.can_sends
    rest = payload[6:]
    output = reader.update([consecutive(1, rest[:7]), consecutive(2, rest[7:])], now + 0.02)
    assert output.vin == DONOR and output.state == RadarDonorVinState.CLEANUP
    output = reader.update([], now + 0.03)
    sends += output.can_sends
    assert [s.dat[:3] for s in output.can_sends] == [b"\x02\x3e\x80", b"\x02\x10\x01"]
    reader.update([rx(b"\x50\x01")], now + 0.04)
    sends += reader.update([], now + 0.05).can_sends
    output = reader.update([rx(b"\x50\x01")], now + 0.06)
    assert output.state == RadarDonorVinState.COMPLETE and output.vin == DONOR and output.failure is None

    lib = safety()
    assert sends and all(s.address == RADAR_UDS_TX and s.src == RADAR_UDS_BUS for s in sends)
    assert all(tx(lib, (s.address, s.dat, s.src)) for s in sends)
    lib.set_controls_allowed(True)
    assert not any(tx(lib, (s.address, s.dat, s.src)) for s in sends)
    lib = safety(2)
    assert not any(tx(lib, (s.address, s.dat, s.src)) for s in sends)

  def test_short_vin_fails_and_cleans_up(self):
    reader = RadarDonorVinReader()
    reader.start(0.0)
    now = drive_to_read(reader, 0.0, [])
    reader.update([], now)
    output = reader.update([rx(b"\x62\xf1\x90ABC")], now + 0.01)
    assert output.failure == RadarDonorVinFailure.INVALID_VIN and output.state == RadarDonorVinState.CLEANUP
    assert output.vin is None

  def test_times_out_waiting_for_f190(self):
    reader = RadarDonorVinReader()
    reader.start(0.0)
    now = drive_to_read(reader, 0.0, [])
    reader.update([], now)
    output = reader.update([], now + RadarDonorVinReader.RESPONSE_TIMEOUT)
    assert output.failure == RadarDonorVinFailure.TIMEOUT and output.state == RadarDonorVinState.CLEANUP

  def test_response_pending_extends_the_wait(self):
    reader = RadarDonorVinReader()
    reader.start(0.0)
    now = drive_to_read(reader, 0.0, [])
    reader.update([], now)
    reader.update([rx(b"\x7f\x22\x78")], now + 2.0)
    output = reader.update([], now + 2.0 + RadarDonorVinReader.RESPONSE_TIMEOUT)
    assert output.failure is None
    output = reader.update([], now + 2.0 + RadarDonorVinReader.RESPONSE_PENDING_TIMEOUT)
    assert output.failure == RadarDonorVinFailure.TIMEOUT

  def test_negative_response_fails(self):
    reader = RadarDonorVinReader()
    reader.start(0.0)
    now = drive_to_read(reader, 0.0, [])
    reader.update([], now)
    assert reader.update([rx(b"\x7f\x22\x31")], now + 0.01).failure == RadarDonorVinFailure.NEGATIVE_RESPONSE

  def test_overall_timeout(self):
    reader = RadarDonorVinReader()
    reader.start(0.0)
    reader.update([], 0.0)
    output = reader.update([], RadarDonorVinReader.OVERALL_TIMEOUT)
    assert output.failure == RadarDonorVinFailure.TIMEOUT

  def test_abort_and_idle(self):
    reader = RadarDonorVinReader()
    assert reader.update([], 1.0).state == RadarDonorVinState.IDLE and reader.update([], 1.0).can_sends == ()
    reader.start(0.0)
    reader.update([], 0.0)
    assert reader.abort(0.1).failure == RadarDonorVinFailure.ABORTED
