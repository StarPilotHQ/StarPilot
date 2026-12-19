"""Read Radar VIN: one manual, read-only F190 read of the VIN stored in the retrofit Bosch radar.

Starts only from the Read Radar VIN button (TeslaPreAPRadarReadVin), never by itself, and only once the car is in Park with
the panda in the expected safety mode (a request waits for that). Runs only while disengaged and parked: engaging, the panda
reporting controls allowed, leaving Park or losing the panda link stops it at once and nothing more is sent; the panda independently allows only the
read-only 0x641 frames, and only with the host radar config (safety-param bit 16) while disengaged.

The VIN read is stored only in the private donor VIN file (radar_donor_vin_store), never in Params, log text or the status,
which holds one of the fixed STATUS_* texts. It is the donor VIN from the next car start.
"""
from opendbc.car.can_definitions import CanData
from opendbc.car.tesla.preap.radar_donor_vin import RADAR_UDS_BUS, RADAR_UDS_RX, RadarDonorVinReader, RadarDonorVinState
from openpilot.starpilot.car.tesla.radar_settings import READ_VIN_KEY

STATUS_KEY = "TeslaPreAPRadarVinReadStatus"
STATUS_READING = "reading"
STATUS_SAVED = "saved"
STATUS_ENGAGED = "engaged"
STATUS_STOPPED = "stopped"
STATUS_WAIT_PARK = "wait_park"
STATUS_TIMEOUT = "timeout"
STATUS_FAILED = "failed"
STATUS_ERROR = "error"
STATUSES = (STATUS_READING, STATUS_SAVED, STATUS_ENGAGED, STATUS_STOPPED, STATUS_WAIT_PARK, STATUS_TIMEOUT, STATUS_FAILED, STATUS_ERROR)

# Backstop over the reader's own bounds (20 s for the read, then at most 3 s of cleanup).
MAX_READ_S = 30.0
POLL_FRAMES = 10  # the request is a file read: poll it at 10 Hz, not every frame


class RadarVinReadRunner:
  def __init__(self, params, store_vin):
    self.params = params
    self.store_vin = store_vin
    self.reader: RadarDonorVinReader | None = None
    self.stored = False
    self.started_at = 0.0
    self.requested = False
    self.waiting = False  # wait_park is written once per wait, not read back every frame
    self.clearing = False  # the request was cleared without blocking: ignore it until a poll reads it cleared
    self.frame = 0

  def _finish(self, status: str) -> None:
    self.reader = None
    self.waiting = False
    self.requested = False
    self.clearing = True
    self.params.put(STATUS_KEY, status)
    self.params.put_bool(READ_VIN_KEY, False)

  def fail_safe(self) -> None:
    """End the read after an internal error. Never raises; no error text is stored or logged."""
    self.reader = None
    try:
      self._finish(STATUS_ERROR)
    except Exception:
      pass

  def update(self, can_packets, now: float, engaged: bool, ready: bool) -> list[CanData]:
    """can_packets: this step's (address, dat, src); ready: in Park with the expected panda safety mode.
    Returns the 0x641 frames to send on bus 1."""
    if self.frame % POLL_FRAMES == 0:
      requested = bool(self.params.get_bool(READ_VIN_KEY))
      self.clearing = self.clearing and requested
      self.requested = requested and not self.clearing
    self.frame += 1
    if self.reader is None:
      if not self.requested:
        return []
      if engaged:
        self._finish(STATUS_ENGAGED)
        return []
      if not ready:
        if not self.waiting:
          self.params.put(STATUS_KEY, STATUS_WAIT_PARK)
          self.waiting = True
        return []
      self.waiting = False
      self.reader = RadarDonorVinReader()
      self.reader.start(now)
      self.stored = False
      self.started_at = now
      self.params.put(STATUS_KEY, STATUS_READING)

    if engaged or not ready or not self.requested:
      self._finish(STATUS_STOPPED)
      return []
    if now - self.started_at > MAX_READ_S:
      self._finish(STATUS_TIMEOUT)
      return []

    rx = [CanData(p[0], p[1], p[2]) for p in can_packets if p[0] == RADAR_UDS_RX and p[2] == RADAR_UDS_BUS]
    out = self.reader.update(rx, now)
    if out.vin and not self.stored:
      # Stored as soon as F190 decodes: the cleanup that follows is a courtesy to the radar.
      self.store_vin(out.vin)
      self.stored = True
    if out.state in (RadarDonorVinState.COMPLETE, RadarDonorVinState.FAILED):
      self._finish(STATUS_SAVED if self.stored else STATUS_TIMEOUT if out.failure and out.failure.name == "TIMEOUT" else STATUS_FAILED)
    return [s for s in out.can_sends if s.src == RADAR_UDS_BUS]
