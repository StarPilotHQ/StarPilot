"""Ford PSCM data from BluePilot v0.6.0 core/module_tables.py (d358453a).
Copyright (c) 2020 Comma.ai, Inc., 2024-2026 BluePilot contributors and 2026 StarPilot contributors.
MIT license in opendbc_repo/opendbc/bluepilot_lateral/LICENSE.
"""
from opendbc.car import structs
from opendbc.car.ford.values import CAR

SPEED_KPH = (0., 15., 30., 60., 100., 130., 160., 220.)
TRUCK = (3., 3., 3., 3., 2.5, 2.1999512, 2., 0.099853516)
SUV = (2.5999756,) * 6 + (1.1999512, 0.)
LIMITS = {
  (CAR.FORD_F_150_MK14, b"ML3V-14D003-BD", b"ML34-14D007-EDL"): TRUCK,
  (CAR.FORD_F_150_MK14, b"ML3V-14D003-BD", b"ML34-14D007-BDL"): TRUCK,
  (CAR.FORD_F_150_MK14, b"ML3V-14D003-BD", b"ML34-14D007-EAL"): TRUCK,
  (CAR.FORD_F_150_MK14, b"ML3V-14D003-BD", b"ML34-14D007-BGL"): TRUCK,
  (CAR.FORD_F_150_MK14, b"ML3V-14D003-BD", b"ML34-14D007-ECL"): TRUCK,
  (CAR.FORD_F_150_LIGHTNING_MK1, b"RL38-14D003-AA", b"RL38-14D007-DD"): TRUCK,
  (CAR.FORD_F_150_LIGHTNING_MK1, b"RL38-14D003-AA", b"RL38-14D007-AD"): TRUCK,
  (CAR.FORD_MUSTANG_MACH_E_MK1, b"LJ9C-14D003-GA", b"LJ9C-14D007-ANA"): SUV,
  (CAR.FORD_MUSTANG_MACH_E_MK1, b"LJ9C-14D003-GA", b"LJ9C-14D007-AMA"): SUV,
  (CAR.FORD_MUSTANG_MACH_E_MK1, b"LJ9C-14D003-GA", b"LJ9C-14D007-ARA"): SUV,
  (CAR.FORD_MUSTANG_MACH_E_MK1, b"LJ9C-14D003-HA", b"LJ9C-14D007-KNB"): SUV,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"SL34-14D007-ECD"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"SL34-14D007-BCD"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"SL34-14D007-CCD"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"SL34-14D007-EBD"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"SL34-14D007-BAD"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"SL34-14D007-EFD"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"SL34-14D007-EAD"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"SL34-14D007-EED"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"TL34-14D007-BCA"): TRUCK,
  (CAR.FORD_F_150_MK14, b"RL14-14D003-AC", b"TL34-14D007-BDA"): TRUCK,
  (CAR.FORD_ESCAPE_MK4_5, b"PZ11-14D003-EA", b"PZ11-14D007-ABC"): SUV,
}


def steering_limits(cp):
  if cp.brand != "ford":
    return None
  strategy, data_file = b"\x22\xf1\x88", b"\x22\xf1\x0a"
  ids: dict[bytes, bytes] = {}
  for fw in cp.carFw:
    if fw.brand != "ford" or fw.ecu != structs.CarParams.Ecu.eps or fw.address != 0x730 or fw.subAddress or fw.bus != 0 or not fw.request:
      continue
    request = bytes(fw.request[-1])
    if request in (strategy, data_file):
      value = bytes(fw.fwVersion).rstrip(b"\x00")
      if not value or ids.setdefault(request, value) != value:
        return None
  return LIMITS.get((cp.carFingerprint, ids.get(strategy, b""), ids.get(data_file, b"")))
