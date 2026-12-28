"""Passive Tesla query-wiring selection; live firmware still owns vehicle identity."""

# The Pre-AP retrofit radar occupies bus 1. Keep diagnostics on normal bus 0.
PREAP_BUS0 = {(0, 0x108): 8, (0, 0x118): 6, (0, 0x155): 8, (0, 0x20A): 8, (0, 0x370): 8}
PREAP_RADAR_LAYOUT = {**PREAP_BUS0, (1, 0x300): 8, (1, 0x301): 6}
# The bus 2 pedal can be awake before the radar starts sending tracks.
PREAP_PEDAL_LAYOUT = {**PREAP_BUS0, (2, 0x552): 6}

RAVEN_LAYOUT = {(0, 0x370): 8, (1, 0x155): 8, (1, 0x20A): 8, (1, 0x368): 8, (2, 0x488): 4, (2, 0x27D): 3,
                (4, 0x106): 8, (4, 0x1F8): 8, (4, 0x256): 8, (5, 0x410): 8, (6, 0x2BF): 8}

HW1_NORMAL_BUS0_LAYOUT = {(0, 0x108): 8, (0, 0x155): 8, (0, 0x20A): 8,
                         (0, 0x368): 8, (0, 0x370): 8, (2, 0x488): 4, (2, 0x2B9): 8}

# Modern party-bus layout scopes live queries without granting control.
MODERN_NORMAL_BUS0_LAYOUT = {(0, 0x118): 8, (0, 0x145): 8, (0, 0x155): 8,
                            (0, 0x257): 8, (0, 0x311): 7, (0, 0x370): 8,
                            (2, 0x488): 4, (2, 0x2B9): 8}


def hw1_normal_bus0_topology(fingerprint):
  try:
    return all(fingerprint.get(bus, {}).get(address) == length
               for (bus, address), length in HW1_NORMAL_BUS0_LAYOUT.items())
  except (AttributeError, TypeError, ValueError):
    return False


def normal_bus0_topology(fingerprint):
  if hw1_normal_bus0_topology(fingerprint):
    return True
  try:
    return any(all(fingerprint.get(bus, {}).get(address) == length for (bus, address), length in layout.items())
               for layout in (RAVEN_LAYOUT, MODERN_NORMAL_BUS0_LAYOUT, PREAP_RADAR_LAYOUT, PREAP_PEDAL_LAYOUT))
  except (AttributeError, TypeError, ValueError):
    return False
