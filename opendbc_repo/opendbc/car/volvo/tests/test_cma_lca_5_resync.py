"""A new steering session's first LCA_5 must not be checked against the previous session's last command"""
import numpy as np
import pytest
from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.volvo.tests.test_cma import CMA, interface, packet, sources
from opendbc.safety.tests.libsafety import libsafety_py

LCA_5 = 0x67
SPEED = 23.5  # m/s, where both sessions were lost
SPEED_TO_MS = 0.003977
ANGLE_SCALE = 0.05596
RACK_RATE = 0.2  # deg per 10 ms the simulated rack moves toward the command it follows
REPLACED_TIMEOUT_FRAMES = 5  # volvo_cma.h hands LCA_5 back to stock after 50 ms


def _lca_5_angle(data):
  raw = ((data[6] & 0x7f) << 8) | data[7]
  return (raw - (1 << 15) if raw & (1 << 14) else raw) * ANGLE_SCALE


class Drive:
  def __init__(self, identity, *, speed=SPEED, rack_gain=None):
    """rack_gain: the rack moves at rack_gain deg/s per degree of error; by default at a fixed RACK_RATE."""
    self.identity = identity
    self.speed = speed
    self.rack_gain = rack_gain
    self.mid = CANPacker('volvo_mid_1')
    self.cp, self.ci = interface(identity)
    self.lib = libsafety_py.libsafety
    self.lib.set_alternative_experience(0)  # don't inherit another test's AOL marking
    assert self.lib.set_safety_hooks(self.cp.safetyConfigs[0].safetyModel.raw, self.cp.safetyConfigs[0].safetyParam) == 0
    self.lib.init_tests()
    self.frame = 0
    self.wheel = 0.
    self.rack_cmd = None
    self.rack_cmd_frame = -100
    self.lca_5 = []  # (frame, accepted) for every LCA_5 openpilot sent

  def _incoming(self):
    msgs = [m for m in sources(self.identity, frame=self.frame) if m[0] not in (0x60, 0x16, LCA_5)]
    msgs.append(self.mid.make_can_msg('SPEED', 0, {'SPEED': round(self.speed / SPEED_TO_MS)}))
    msgs.append(self.mid.make_can_msg('PSCM', 2, {'PSCM_ANGLE_SENSOR': self.wheel}))
    if self.frame % 2 == 0:
      msgs.append(self.mid.make_can_msg('LCA_5', 0, {}))
    return msgs

  def step(self, lat_active, target):
    now = 1_000_000_000 + self.frame * 10_000_000
    incoming = self._incoming()
    self.lib.set_timer(self.frame * 10_000)
    for msg in incoming:
      assert self.lib.safety_rx_hook(packet(msg))
    self.lib.safety_tick()
    self.lib.set_controls_allowed(True)
    self.ci.update([(now, incoming)])

    cc = structs.CarControl.new_message()
    cc.latActive = lat_active
    cc.actuators.steeringAngleDeg = target
    _, output = self.ci.apply(cc.as_reader(), now)
    for address, data, bus in output:
      accepted = self.lib.safety_tx_hook(packet((address, data, bus)))
      if address == LCA_5:
        self.lca_5.append((self.frame, accepted))
        if accepted:
          self.rack_cmd, self.rack_cmd_frame = _lca_5_angle(data), self.frame

    # The rack follows openpilot's LCA_5 until panda hands it back to stock, then holds (hands off)
    if self.rack_cmd is not None and self.frame - self.rack_cmd_frame <= REPLACED_TIMEOUT_FRAMES:
      error = self.rack_cmd - self.wheel
      self.wheel += error * self.rack_gain * 0.01 if self.rack_gain else float(np.clip(error, -RACK_RATE, RACK_RATE))
    self.frame += 1

  def run(self, frames, lat_active, target):
    start = self.frame
    for _ in range(frames):
      self.step(lat_active, target)
    return [accepted for frame, accepted in self.lca_5 if frame >= start]


@pytest.mark.parametrize('identity', CMA)
def test_engaging_away_from_the_last_session_is_accepted_from_the_first_frame(identity):
  drive = Drive(identity)
  drive.run(30, True, 0.)  # a session that ends with the wheel straight
  drive.run(10, False, 0.)
  drive.wheel = 1.5  # disengaged, the driver turns the wheel
  drive.run(20, False, 0.)

  accepted = drive.run(150, True, 6.4)
  assert all(accepted)
  assert drive.wheel == pytest.approx(6.4, abs=0.1)
