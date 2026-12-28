"""Which cars report real blind spot data."""

from opendbc.car.byd.values import CAR as BYD
from opendbc.car.chrysler.values import ChryslerFlags
from opendbc.car.ford.values import FordFlags
from opendbc.car.gm.values import GMFlags, VOLT_BSM_CAR
from opendbc.car.honda.values import HondaFlags
from opendbc.car.subaru.values import SubaruFlags
from opendbc.car.tesla.values import CAR as TESLA
from opendbc.car.toyota.values import ToyotaFlags
from opendbc.car.volkswagen.values import VolkswagenFlags

FLAGS = {'toyota': ToyotaFlags.HAS_BSM, 'honda': HondaFlags.HAS_BSM, 'subaru': SubaruFlags.HAS_BSM, 'ford': FordFlags.HAS_BSM,
         'gm': GMFlags.HAS_BSM, 'volkswagen': VolkswagenFlags.HAS_BSM, 'chrysler': ChryslerFlags.HAS_BSM}


def blind_spot_sensors(cp) -> bool:
  brand, car = getattr(cp, 'brand', None), getattr(cp, 'carFingerprint', '')
  if brand in FLAGS:
    # The Volt flag is set for the whole model, with or without the option, so it is not proof of sensors.
    return bool(getattr(cp, 'flags', 0) & FLAGS[brand]) and not (brand == 'gm' and car in VOLT_BSM_CAR)
  if brand in ('hyundai', 'mazda'):
    return bool(getattr(getattr(cp, 'deprecated', None), 'enableBsm', False))
  # These read a required message every frame, so the car is not valid without it.
  return (brand == 'tesla' and car in set(TESLA) - {TESLA.TESLA_MODEL_S_PREAP}) or (brand == 'byd' and car in set(BYD))
