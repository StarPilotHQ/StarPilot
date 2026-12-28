"""
Copyright (c) 2026-, Zeph Leggett.

This file is part of jetlink and is licensed under the MIT License.
See the LICENSE file in the root directory for more details.

Which way the comma reaches the internet, for a model download that prefers
Wi-Fi: the interface of the default route, as openpilot's hardware layer
reads it (get_default_route_iface), from /proc/net/route.

The owner watches it twice a second to start a waiting download the moment
Wi-Fi comes back, so this is the standard library and one small file read.
"""
from __future__ import annotations

from pathlib import Path

ROUTES = Path('/proc/net/route')

# what the comma's own interfaces are, by name: Wi-Fi and Ethernet cost
# nothing; the modem's interfaces are cellular. The gadget's usb0 never
# carries the default route: the comma serves the Jetson's network
WIFI_PREFIXES = ('wlan', 'eth', 'en')
CELL_PREFIXES = ('rmnet', 'wwan', 'ccmni', 'ppp')

# route_kind()'s answers
WIFI, CELL, NONE, UNKNOWN = 'wifi', 'cell', 'none', 'unknown'

_RTF_UP = 0x1


def default_route(routes: Path | None = None) -> str | None:
  """The interface of the default route with the lowest metric, or None
  without one. Raises OSError where there is no route table (not Linux)."""
  best = None
  with open(ROUTES if routes is None else routes) as f:
    for line in f.readlines()[1:]:
      fields = line.split()
      if len(fields) < 7 or fields[1] != '00000000':
        continue
      try:
        if not int(fields[3], 16) & _RTF_UP:
          continue
        metric = int(fields[6])
      except ValueError:
        continue
      if best is None or metric < best[0]:
        best = (metric, fields[0])
  return best[1] if best else None


def route_kind(routes: Path | None = None) -> str:
  """WIFI, CELL, NONE (no default route) or UNKNOWN: an interface of no
  known kind, or a machine without a route table, which a download takes as
  free to use, as a PC on its own network is. Never raises."""
  try:
    iface = default_route(routes)
  except OSError:
    return UNKNOWN
  if iface is None:
    return NONE
  if iface.startswith(WIFI_PREFIXES):
    return WIFI
  if iface.startswith(CELL_PREFIXES):
    return CELL
  return UNKNOWN


def route_mark(routes: Path | None = None) -> str | None:
  """The default route's interface as a mark that changes when the network
  does: the owner starts a waiting download again on a change. None on a
  read error, which is no change. Never raises."""
  try:
    return default_route(routes) or ''
  except OSError:
    return None
