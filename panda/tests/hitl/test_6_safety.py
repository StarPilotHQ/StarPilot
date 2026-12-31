import time

from opendbc.car.structs import CarParams
from panda import Panda
from panda.tests.hitl.base import PandaTestCase, panda_test


HEARTBEAT_ENGAGED_MISMATCHES = 3


class TestSafety(PandaTestCase):
  def test_safety_nooutput(self):
    p = self.p
    p.set_safety_mode(CarParams.SafetyModel.silent)
    p.set_can_loopback(True)

    # send a message on bus 0
    p.can_send(0x1aa, b"message", 0)

    # confirm receive nothing
    time.sleep(0.05)
    r = p.can_recv()
    # bus 192 is messages blocked by TX safety hook on bus 0
    assert len([x for x in r if x[2] != 192]) == 0
    assert len([x for x in r if x[2] == 192]) == 1

  def test_power_save_car_mode(self):
    p = self.p
    p.set_safety_mode(CarParams.SafetyModel.toyota, 73)
    p.set_power_save(1)
    h = p.health()
    assert h['safety_mode'] == CarParams.SafetyModel.toyota
    assert not h['power_save_enabled']

  def test_engaged_mismatch(self):
    p = self.p
    p.set_safety_mode(CarParams.SafetyModel.allOutput)

    t = time.monotonic()
    while (time.monotonic() - t) < HEARTBEAT_ENGAGED_MISMATCHES + 1:
      p.send_heartbeat(engaged=True)
      assert p.health()['controls_allowed']
      time.sleep(0.1)

    # the first tick lands anywhere in the first second
    t = time.monotonic()
    while (h := p.health())['controls_allowed'] and (time.monotonic() - t) < HEARTBEAT_ENGAGED_MISMATCHES + 1:
      p.send_heartbeat(engaged=False)
      time.sleep(0.1)
    assert not h['controls_allowed']
    assert time.monotonic() - t >= HEARTBEAT_ENGAGED_MISMATCHES - 1
    assert h['safety_mode'] == CarParams.SafetyModel.allOutput


FAULT_HEARTBEAT_LOOP_WATCHDOG_BIT = 26
RATE_FAULT_BITS = {
  19: 2,   # FDCAN1_IT0
  20: 3,   # FDCAN2_IT0
  159: 4,  # FDCAN3_IT0
  8: 5,    # EXTI2, fan tach
  54: 7,   # TIM6_DAC, interrupt timer
  77: 15,  # OTG_HS, USB
  43: 21,  # TIM8_BRK_TIM12, tick
  40: 23,  # EXTI15_10, SPI CS
}
# sound DMAs, only registered on cuatro
CUATRO_RATE_FAULT_BITS = {
  11: 27,   # DMA1_Stream0
  129: 27,  # BDMA_Channel0
}


class TestInterruptFaults(PandaTestCase):
  panda_types = (Panda.HW_TYPE_RED_PANDA, Panda.HW_TYPE_TRES, Panda.HW_TYPE_CUATRO)

  def setUp(self):
    super().setUp()
    self.p._require_fault_injection(h7=True)

  def _clean_start(self):
    p = self.p
    p.reset()
    p.set_safety_mode(CarParams.SafetyModel.allOutput)
    p.set_heartbeat_disabled()
    # The missing interrupt check skips the first monitoring window.
    time.sleep(2.5)
    h = p.health()
    assert h['faults'] == 0, f"faults {h['faults']:#x}"

  def _assert_fault_raised(self, fault_bit):
    t = time.monotonic()
    while not ((h := self.p.health())['faults'] & (1 << fault_bit)) and (time.monotonic() - t) < 5:
      time.sleep(0.05)
    assert h['faults'] & (1 << fault_bit), f"faults {h['faults']:#x}"
    assert h['safety_mode'] == CarParams.SafetyModel.allOutput

  @panda_test(timeout=3*60)
  def test_interrupt_rate_limit(self):
    p = self.p
    rate_fault_bits = RATE_FAULT_BITS | (CUATRO_RATE_FAULT_BITS if p.get_type() == Panda.HW_TYPE_CUATRO else {})
    for irq, fault_bit in rate_fault_bits.items():
      with self.subTest(irq=irq):
        self._clean_start()
        p.inject_interrupt_fault(8, irq)
        self._assert_fault_raised(fault_bit)
    p.reset()

  def test_heartbeat_loop_watchdog(self):
    p = self.p
    self._clean_start()
    # stall the tick longer than the watchdog allows, flagged on the first tick after
    p.inject_interrupt_fault(0)
    time.sleep(1)
    p.inject_interrupt_fault(7)
    self._assert_fault_raised(FAULT_HEARTBEAT_LOOP_WATCHDOG_BIT)
    p.reset()
