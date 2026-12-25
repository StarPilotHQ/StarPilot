"""V40 (C1): the ECM dropping ACC in OP's takeover hold ends it as a plain pcmDisable (handoff 0.66 B2 / 0.67).

volvo_c1.h volvo_c1_tko_update drops the controls on the ECM's own drop (0x145 byte 7 bits 1-0 no longer 0b11). OP's hold
flags (c1_tko_hold, c1_c2_hold) kept cruiseState.enabled True until its stage machine caught up, and selfdrived saw the
panda's refusal first: TAKE CONTROL IMMEDIATELY / Controls Mismatch at a standstill on routes 8f, 92, 94 and 9d. CarState
now reads ACC off from that same 0x145, in the takeover only (the C2 hold alone doesn't follow the ECM, as in the panda)."""
import gzip
import json
import os

import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, CanData
from opendbc.car.volvo.carstate import CarState
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR, DBC

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "testdata", "c1_ecm_drop_holds.json.gz")
ECM_ENGAGED = bytes.fromhex("a91068fc86e2d1ff")  # 0x145, byte 7 bits 1-0 = 0b11
ECM_DROPPED = bytes.fromhex("a11068fc86ef01fe")  # route 8e 539.25: a1/fe
packer = CANPacker(DBC[CAR.VOLVO_V40][Bus.pt])


def carstate():
  cp = CarInterface._get_params(CarInterface.get_non_essential_params(CAR.VOLVO_V40), CAR.VOLVO_V40,
                                {0: {}, 1: {}, 2: {}}, [], True, False, False)
  cs = CarState(cp)
  return cs, cs.get_can_parsers(cp)


class Drive:
  def __init__(self):
    self.cs, self.parsers = carstate()
    self.t = 0

  def step(self, ecm=(), cam_active=False):
    self.t += 10_000_000
    frames = [CanData(0x145, dat, 0) for dat in ecm]
    frames.append(CanData(*packer.make_can_msg("FSM0", 2, {"ACCStatusOnOff": 1, "ACCStatusActive": int(cam_active)})))
    for parser in self.parsers.values():
      parser.update([(self.t, frames)])
    return self.cs.update(self.parsers).cruiseState.enabled

  def hold(self, tko=True, c2=True):
    self.cs.c1_tko_hold, self.cs.c1_c2_hold = tko, c2


def test_the_ecm_drop_in_the_takeover_reads_acc_off_in_that_frame():
  drive = Drive()
  drive.hold()
  assert all(drive.step([ECM_ENGAGED]) for _ in range(20))
  assert not drive.step([ECM_DROPPED])  # the frame the panda drops the controls
  drive.hold(tko=False, c2=True)  # the controller ends the takeover; its C2 hold flag lags (10-190 ms on the routes)
  assert not any(drive.step([ECM_DROPPED]) for _ in range(19))
  drive.hold(tko=False, c2=False)
  assert not drive.step([ECM_DROPPED])
  drive.hold()  # the next takeover hold starts clean
  assert drive.step([ECM_ENGAGED])


def test_a_drop_anywhere_in_the_batch_counts():
  # volvo_c1.h ends the takeover on the first such frame for good, even if a later one reads engaged again
  drive = Drive()
  drive.hold()
  drive.step([ECM_ENGAGED])
  assert not drive.step([ECM_DROPPED, ECM_ENGAGED])
  assert not drive.step([ECM_ENGAGED])


def test_the_c2_hold_alone_does_not_follow_the_ecm():
  drive = Drive()
  drive.hold(tko=False, c2=True)
  assert all(drive.step([ECM_DROPPED]) for _ in range(20))


def test_the_cameras_own_acc_still_counts():
  drive = Drive()
  drive.hold()
  drive.step([ECM_DROPPED])
  assert drive.step([ECM_DROPPED], cam_active=True)


def test_no_hold_no_change():
  drive = Drive()
  assert not any(drive.step([ECM_DROPPED]) for _ in range(5))
  assert not any(drive.step([ECM_ENGAGED]) for _ in range(5))


def load_cases():
  with gzip.open(FIXTURE, "rt") as f:
    return json.load(f)


@pytest.mark.parametrize("case", load_cases(), ids=lambda c: c["route"])
def test_logged_ecm_drops_read_acc_off_at_the_drop(case):
  """The 7 ECM drops in OP's takeover hold on routes 8d-a3 (4 logged a Controls Mismatch 48-80 ms after the drop, the first
  native refusal at 39-70 ms). With the logged 0x145/0x30 and the hold flags as the controller set them, ACC reads off in the
  drop's own CAN batch and stays off."""
  cs, parsers = carstate()
  off_at = None
  for t, frames in case["batches"]:  # t in 0.1 ms from the drop
    cs.c1_tko_hold = t < case["tko_end"]
    cs.c1_c2_hold = t < case["c2_end"]
    data = [CanData(a, bytes.fromhex(d), b) for a, d, b in frames]
    for parser in parsers.values():
      parser.update([(1_000_000_000 + t * 100_000, data)])
    enabled = cs.update(parsers).cruiseState.enabled
    if t < 0:
      assert enabled, (case["route"], t)  # the hold before the drop
    elif off_at is None and not enabled:
      off_at = t
    elif off_at is not None:
      assert not enabled, (case["route"], t)
  assert off_at == min(t for t, _ in case["batches"] if t >= 0)  # the drop's own batch


def test_without_the_fix_the_logged_drops_kept_acc_on(monkeypatch):
  # negative control: with the latch blind to 0x145 (the old CarState), every logged drop batch reads ACC on, since the hold
  # flags were still set at the drop
  import opendbc.car.volvo.carstate as carstate_module
  real = carstate_module.eucd_all_frames
  monkeypatch.setattr(carstate_module, "eucd_all_frames", lambda cp, name: [] if name == "ECM3" else real(cp, name))
  for case in load_cases():
    cs, parsers = carstate()
    cs.c1_tko_hold = cs.c1_c2_hold = True
    t, frames = next((t, f) for t, f in case["batches"] if t >= 0)
    for parser in parsers.values():
      parser.update([(1_000_000_000, [CanData(a, bytes.fromhex(d), b) for a, d, b in frames])])
    assert cs.update(parsers).cruiseState.enabled, case["route"]
