from openpilot.cereal import messaging

MAX_AGE_NS = 50_000_000


class RadarStopCompanion:
  def __init__(self, sock):
    self.sock = sock
    self.samples = {}

  def current(self, source_ns, now_ns):
    if not 0 < source_ns <= now_ns or now_ns - source_ns > MAX_AGE_NS:
      return False

    for _ in range(32):
      event = messaging.recv_one_or_none(self.sock)
      if event is None:
        break
      stamp = int(event.logMonoTime)
      if 0 < stamp <= now_ns and now_ns - stamp <= MAX_AGE_NS:
        data = event.starpilotCarState
        self.samples[stamp] = (self.samples.get(stamp, True) and event.valid and data.sourceCarStateMonoTime == stamp
                               and data.toyotaRadarBrakeHold)
    else:
      self.samples.clear()
      return False

    self.samples = {stamp: valid for stamp, valid in self.samples.items() if now_ns - stamp <= MAX_AGE_NS}
    return self.samples.get(source_ns, False) and self.samples[max(self.samples)]
