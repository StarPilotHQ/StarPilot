"""Platform groupings and baseline gains for StarPilot's Ford lateral controllers.

Kept outside opendbc/bluepilot_lateral so StarPilot's pinned upstream BluePilot copy remains pristine.
"""
from opendbc.car.ford.values import CAR, FordFlags

FORD_CD6_CARS: frozenset[str] = frozenset((
  str(CAR.FORD_EXPLORER_MK6),
  "LINCOLN_AVIATOR_MK2",
))

FORD_NEXTEER_T3T6_CD6_CARS: frozenset[str] = FORD_CD6_CARS

FORD_ANGLE_CARS: frozenset[str] = frozenset(
  str(car) for car in CAR if not (int(car.config.flags) & int(FordFlags.LKA_STEERING))
) | frozenset(("LINCOLN_AVIATOR_MK2", "LINCOLN_NAVIGATOR_MK4"))

ANGLE_GAIN_LINCOLN_AVIATOR = (1.00, 1.15)
ANGLE_GAIN_LINCOLN_AVIATOR_CARS: frozenset[str] = FORD_CD6_CARS

ANGLE_GAIN_MACH_E = (0.92, 1.10)
ANGLE_GAIN_MACH_E_CARS: frozenset[str] = frozenset((str(CAR.FORD_MUSTANG_MACH_E_MK1),))

ANGLE_GAIN_CANFD_BOF_CARS: frozenset[str] = frozenset((
  str(CAR.FORD_F_150_MK14),
  str(CAR.FORD_F_150_LIGHTNING_MK1),
  str(CAR.FORD_EXPEDITION_MK4),
  "LINCOLN_NAVIGATOR_MK4",
  str(CAR.FORD_RANGER_MK2),
))

ANGLE_GAIN_CANFD_SUV_CARS: frozenset[str] = frozenset((str(CAR.FORD_ESCAPE_MK4_5),))
