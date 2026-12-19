
from openpilot.cereal import messaging
from openpilot.starpilot.longitudinal.tests.test_cruise_ceiling import messages

BOOT = 101_000_000_000
NOW = 100_000_000_000
DRIVE = NOW - 10_000_000_000


class Frame(dict):
  def __init__(self):
    super().__init__(messages()[0])
    device = messaging.new_message('deviceState')
    device.deviceState.started = True
    device.deviceState.startedMonoTime = DRIVE
    self['deviceState'] = device.deviceState
    self.logMonoTime = dict.fromkeys(self, NOW - 5_000_000)
    self.valid = dict.fromkeys(self, True)
    self.alive = dict.fromkeys(self, True)
    self['carControl'].longActive = True
    self['carState'].canValid = True
    self['carControl'].enabled = True
    self['modelV2'].timestampEof = BOOT - 5_000_000
    self.seen = dict.fromkeys(self, True)
    self.recv_time = dict.fromkeys(self, (NOW - 5_000_000) / 1e9)

  def all_checks(self, services):
    return all(self.valid[name] and self.alive[name] for name in services)
