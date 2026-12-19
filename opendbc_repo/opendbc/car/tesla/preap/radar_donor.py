"""Pre-AP Bosch radar host config: the host-to-panda 0x560 stream (safety-param bit 16).

0x560 never goes on the car: the panda consumes it (tesla_preap.h tx hook) and keeps the radar gateway silent until all three
records have arrived with useRadar set. Record 0 carries the 0x2A9 radar position (0 Model S pre-facelift, 1 Model S facelift,
2 Model X) and EPAS type (0 Bosch L538, 1 L405, 2 Mando FGR64, 3 VGR66, 4 VGR66 Gen3); records 0-2 carry an optional donor
VIN. With a donor VIN the panda puts it in the radar's 0x2B9 VIN records and sets the 0x2A9 4WD bit from VIN char 8, so a
salvage radar sees the car it came from. No donor = 17 spaces = this car, no substitution.

Layout as NotAutopilot (naponsp-alpha, teslacan.create_radar_vin_msg). The stream follows BogPilot's link state machine: it
runs only while the panda reports the expected preAP mode and param and the gateway is not seen open (no returned gateway
frame on src 129), stops once the gateway frames come back, re-arms on a panda re-init, and never sends while engaged or while
the panda allows controls (the panda ignores 0x560 then anyway).

Never log the VIN. Raw CAN still carries it: the frames are in sendcan and come back as rejected echoes in can.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from opendbc.car.can_definitions import CanData
from opendbc.car.tesla.preap.radar_valid import GTW_ECHO_ADDRS, GTW_ECHO_SRC

RADAR_VIN_ADDR = 0x560
RADAR_VIN_BUS = 0
VIN_LEN = 17
POSITIONS = (0, 1, 2)
EPAS_TYPES = (0, 1, 2, 3, 4)
_VIN_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")


def normalize_radar_donor_vin(value) -> str:
  """A 17-character donor VIN (A-Z, 0-9; separators dropped, case folded), or "" when the value is not one."""
  if isinstance(value, bytes):
    text = value.decode("ascii", errors="ignore")
  else:
    text = "" if value is None else str(value)
  vin = "".join(ch for ch in text.upper() if ch in _VIN_CHARS)
  return vin if len(vin) == VIN_LEN else ""


def create_radar_vin_msg(record: int, vin: str, use_radar: bool, position: int, epas_type: int) -> CanData:
  """One 0x560 record. 0: [0, 1, flags, 0, 0, VIN 0-2], flags useRadar | position << 1 | EPAS << 3; 1: VIN 3-9; 2: VIN 10-16."""
  if position not in POSITIONS or epas_type not in EPAS_TYPES:
    raise ValueError("Invalid radar position or EPAS type")
  if vin != "" and normalize_radar_donor_vin(vin) != vin:
    raise ValueError("Invalid donor VIN")
  padded = (vin + " " * VIN_LEN)[:VIN_LEN].encode("ascii")
  if record == 0:
    flags = int(bool(use_radar)) | (position << 1) | (epas_type << 3)
    dat = bytes((0, 1, flags, 0, 0)) + padded[0:3]
  elif record == 1:
    dat = b"\x01" + padded[3:10]
  elif record == 2:
    dat = b"\x02" + padded[10:17]
  else:
    raise ValueError("0x560 record must be 0, 1 or 2")
  return CanData(RADAR_VIN_ADDR, dat, RADAR_VIN_BUS)


def gateway_echo(can_list) -> bool:
  """True when this step's CAN holds a returned gateway frame: the panda's radar gateway is open."""
  return any(src == GTW_ECHO_SRC and address in GTW_ECHO_ADDRS for _, packets in can_list for address, _, src in packets)


@dataclass(frozen=True)
class LinkInput:
  """What the host knows about the panda this step (pandaStates of the panda on bus 0, and the CAN echoes)."""
  safety_ok: bool = False          # the panda shows the preAP mode with the expected param
  safety_key: tuple | None = None  # (model, param), for transition detection
  uptime: int | None = None
  heartbeat_lost: bool = False
  controls_allowed: bool = False
  new_sample: bool = False         # a new pandaStates sample arrived this step
  gtw_echo: bool = False           # a returned gateway frame arrived this step


class Link(IntEnum):
  WAIT_SAFETY = 0   # no panda in the expected mode yet
  STREAM = 1        # gateway not seen open: send the three records at 10 Hz while allowed
  OPEN = 2          # gateway frames seen within OPEN_HOLD_FRAMES: stop


OPEN_HOLD_FRAMES = 30   # 0.3 s at 100 Hz; the gateway repeats frames every 10-20 ms once open
LOST_FRAMES = 30        # 0.3 s without a gateway frame while OPEN and disengaged: re-arm (a same-mode re-init shows nothing else)


class RadarDonorStream:
  """The 0x560 config as a link state machine keyed on what the panda reports.

  Re-arms on a safety model/param transition, a panda uptime decrease (reboot), heartbeatLost, or gateway frames absent for
  LOST_FRAMES while disengaged. The panda clears the config on every safety init and keeps its gateway closed until all three
  records arrived. When the first pandaStates sample already shows the expected mode, the panda kept a config from an earlier
  process that this one cannot see: then nothing is sent outside Park until the panda shows a re-init, so a setting changed
  meanwhile is never applied while driving.
  """

  def __init__(self, position: int, epas_type: int, donor_vin: str = ""):
    if position not in POSITIONS or epas_type not in EPAS_TYPES:
      raise ValueError("Invalid radar position or EPAS type")
    vin = normalize_radar_donor_vin(donor_vin)
    if donor_vin and vin != donor_vin:
      raise ValueError("Invalid donor VIN")
    self.position = position
    self.epas_type = epas_type
    self.vin = vin
    self.record = 0
    self.state = Link.WAIT_SAFETY
    self.frame = 0
    self.last_echo_frame: int | None = None
    self.safety_key = None
    self.uptime: int | None = None
    self.first_sample_seen = False
    self.inherited = False
    self.rearms = 0
    self.sent = 0

  def __repr__(self):
    return f"RadarDonorStream(state={self.state.name}, position={self.position}, epas={self.epas_type}, donor={bool(self.vin)})"

  def _rearm(self, reinit: bool) -> None:
    self.rearms += 1
    self.last_echo_frame = None
    self.record = 0
    if reinit:
      self.inherited = False
    self.state = Link.STREAM

  def observe(self, link: LinkInput | None) -> None:
    self.frame += 1
    if link is None:
      self.state = Link.WAIT_SAFETY
      return
    if link.gtw_echo:
      self.last_echo_frame = self.frame
    if link.new_sample:
      first = not self.first_sample_seen
      self.first_sample_seen = True
      if first and link.safety_ok:
        self.inherited = True
      reinit = ((self.safety_key is not None and link.safety_key != self.safety_key) or
                (self.uptime is not None and link.uptime is not None and link.uptime < self.uptime) or link.heartbeat_lost)
      self.safety_key = link.safety_key
      self.uptime = link.uptime
      if not link.safety_ok:
        self.state = Link.WAIT_SAFETY
        self.last_echo_frame = None
        if reinit:
          self.inherited = False
        return
      if reinit or self.state == Link.WAIT_SAFETY:
        self._rearm(reinit)
    if self.state == Link.WAIT_SAFETY:
      return
    recent = self.last_echo_frame is not None and self.frame - self.last_echo_frame <= OPEN_HOLD_FRAMES
    if self.state == Link.STREAM and recent:
      self.state = Link.OPEN
    elif self.state == Link.OPEN:
      gone = self.last_echo_frame is None or self.frame - self.last_echo_frame > LOST_FRAMES
      if gone and not link.controls_allowed:
        self._rearm(False)

  def update(self, frame: int, engaged: bool, link: LinkInput | None, in_park: bool) -> list[CanData]:
    """One 100 Hz step. Returns at most one 0x560 record, on every tenth frame."""
    self.observe(link)
    if self.state != Link.STREAM or frame % 10 != 0 or link is None or not link.safety_ok:
      return []
    if engaged or link.controls_allowed or (self.inherited and not in_park):
      return []
    msg = create_radar_vin_msg(self.record, self.vin, True, self.position, self.epas_type)
    self.record = (self.record + 1) % 3
    self.sent += 1
    return [msg]
