"""What the comma tells an iPhone about itself, and the link settings it proposes. Values a road test may need to change live here."""
from __future__ import annotations

from typing import NamedTuple

SOURCE_VERSION = '950.7.1'
AIRPLAY_PORT = 7000

NAME = 'StarPilot'
MODEL = 'StarPilot Guidance'
MANUFACTURER = 'StarPilot'
FIRMWARE_VERSION = '1.0'
HARDWARE_VERSION = '1.0'
LANGUAGE = 'en'
CURRENT_DRAW_MA = 5

BLUETOOTH_COMPONENT = 11
WIRELESS_COMPONENT = 12
GUIDANCE_COMPONENT = 13


class GuidanceLimits(NamedTuple):
  """Text lengths leave room for long road signs; storage covers the steps a phone sends ahead of time."""
  current_road: int = 120
  destination: int = 120
  after_road: int = 120
  description: int = 200
  maneuvers: int = 24
  lane_description: int = 120
  lanes: int = 24


GUIDANCE_LIMITS = GuidanceLimits()


class LinkProposal(NamedTuple):
  window: int
  max_packet: int
  retransmit_ms: int
  ack_ms: int
  max_retries: int
  max_acks: int


CONTROL_SESSION = 21
CONTROL_SESSION_VERSION = 2

# A certificate fits one packet. The resend time outlasts a sleeping Bluetooth link, and nine tries end a dead one in ~12 s.
BLUETOOTH_LINK = LinkProposal(window=6, max_packet=3072, retransmit_ms=1200, ack_ms=200, max_retries=9, max_acks=3)
# The tunnel runs over TCP, so the link does no acknowledgements of its own.
TUNNEL_LINK = LinkProposal(window=6, max_packet=8192, retransmit_ms=0, ack_ms=0, max_retries=0, max_acks=0)

FEATURE_BITS = (1, 5, 6, 7, 10, 13, 15, 16, 17, 25, 28, 30, 32, 37, 38)
STATUS_FLAGS = 4

# The picture is thrown away: a small 5:3 panel (7 inches) at half the usual rate.
DISPLAY_PIXELS = (800, 480)
DISPLAY_MM = (152, 91)
DISPLAY_FPS = 30
DISPLAY_FEATURES = 1 << 3   # high-fidelity touch; there is no knob
RIGHT_HAND_DRIVE = False

HID_VENDOR = 0xFFFF         # not assigned to any company
HID_PRODUCT = 1
