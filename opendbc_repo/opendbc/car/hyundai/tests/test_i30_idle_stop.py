import unittest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.carstate import ISG_RESTART_GRACE_FRAMES
from opendbc.car.hyundai.fingerprints import FW_VERSIONS
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, DBC


def i30_interface():
  model = CAR.HYUNDAI_I30_2026
  fp = gen_empty_fingerprint()
  fp[2].update(dict.fromkeys((0x340, 0x420, 0x421, 0x485), 8))
  firmware = [structs.CarParams.CarFw.new_message(ecu=int(ecu), address=address, subAddress=subaddress or 0, fwVersion=versions[0])
              for (ecu, address, subaddress), versions in FW_VERSIONS[model].items()]
  return CarInterface(CarInterface.get_params(model, fp, firmware, False, False, False))


class TestI30IdleStop(unittest.TestCase):
  def setUp(self):
    ci = i30_interface()
    self.state, self.parsers = ci.CS, ci.can_parsers
    self.packer = CANPacker(DBC[CAR.HYUNDAI_I30_2026][Bus.pt])
    self.frame = 0
    self.fault(isg=0, unavailable=0)  # registers the lazily parsed messages

  def fault(self, isg, unavailable=1, fault=0, speed=0.):
    self.frame += 1
    msgs = [
      self.packer.make_can_msg("MDPS12", 0, {"CF_Mdps_ToiUnavail": unavailable, "CF_Mdps_ToiFlt": fault}),
      self.packer.make_can_msg("WHL_SPD11", 0, {f"WHL_SPD_{w}": speed for w in ("FL", "FR", "RL", "RR")}),
    ]
    if isg is not None:
      msgs.append(self.packer.make_can_msg("LVR12", 0, {"CF_Lvr_IsgState": isg}))
    self.parsers[Bus.pt].update((self.frame * 10_000_000, msgs))
    return self.state.update(self.parsers).steerFaultTemporary

  def test_engine_stop_is_not_a_steer_fault(self):
    self.assertTrue(self.fault(isg=0))
    self.assertFalse(self.fault(isg=1))

  def test_real_fault_and_motion_still_report(self):
    self.assertTrue(self.fault(isg=1, fault=1))
    self.assertTrue(self.fault(isg=1, speed=20.))

  def test_restart_grace_expires(self):
    for restart_state in (0, 2, 3):
      with self.subTest(restart_state=restart_state):
        self.assertFalse(self.fault(isg=1))
        for _ in range(ISG_RESTART_GRACE_FRAMES - 1):
          self.assertFalse(self.fault(isg=restart_state))
        self.assertTrue(self.fault(isg=restart_state))

  def test_requires_fresh_idle_stop_state(self):
    self.assertFalse(self.fault(isg=1))
    for _ in range(5):
      self.fault(isg=None)
    self.assertTrue(self.fault(isg=None))

  def test_grace_does_not_cover_a_new_unavailability(self):
    self.assertFalse(self.fault(isg=1))
    self.assertFalse(self.fault(isg=0, unavailable=0))
    self.assertTrue(self.fault(isg=0))


if __name__ == '__main__':
  unittest.main()
