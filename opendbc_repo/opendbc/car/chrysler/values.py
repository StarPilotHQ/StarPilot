from collections import defaultdict
from enum import IntFlag
from dataclasses import dataclass, field

from opendbc.car import Bus, CarSpecs, DbcDict, PlatformConfig, Platforms, uds
from opendbc.car.structs import CarParams
from opendbc.car.docs_definitions import CarHarness, CarDocs, CarParts
from opendbc.car.fw_query_definitions import FwQueryConfig, Request, p16

Ecu = CarParams.Ecu


class ChryslerSafetyFlags(IntFlag):
  RAM_DT = 1
  RAM_HD = 2
  JEEP_BRAKE_HOLD = 4
  AOL_PACIFICA_HYBRID_SET_GUARD = 8
  PACIFICA_HYBRID_ECO = 16
  # WK2 2019-21 alpha long only. Distinct from brake-hold (4) and Pacifica Eco (16).
  LONG_CONTROL = 32


class ChryslerFlags(IntFlag):
  # Detected flags
  HIGHER_MIN_STEERING_SPEED = 1
  HAS_BSM = 2  # blind spot monitoring
  STEERING_SPEED_BYPASS = 4
  JEEP_BRAKE_HOLD_AVAILABLE = 8
  # WK2 2019-21 fingerprints: admits alpha longitudinal (DAS_3 OP long).
  # Bit 128: bits 4–6 (16/32/64) are Pacifica Hybrid Eco mph in cp.flags.
  ALPHA_LONG_AVAILABLE = 128


@dataclass
class ChryslerCarDocs(CarDocs):
  package: str = "Adaptive Cruise Control (ACC)"
  car_parts: CarParts = field(default_factory=CarParts.common([CarHarness.fca]))


@dataclass
class ChryslerPlatformConfig(PlatformConfig):
  dbc_dict: DbcDict = field(default_factory=lambda: {
    Bus.pt: 'chrysler_pacifica_2017_hybrid_generated',
    Bus.radar: 'chrysler_pacifica_2017_hybrid_private_fusion',
  })


@dataclass(frozen=True)
class ChryslerCarSpecs(CarSpecs):
  minSteerSpeed: float = 3.8  # m/s


class CAR(Platforms):
  # Chrysler
  CHRYSLER_PACIFICA_2018_HYBRID = ChryslerPlatformConfig(
    [ChryslerCarDocs("Chrysler Pacifica Hybrid 2017-18")],
    ChryslerCarSpecs(mass=2242., wheelbase=3.089, steerRatio=16.2),
  )
  CHRYSLER_PACIFICA_2019_HYBRID = ChryslerPlatformConfig(
    [ChryslerCarDocs("Chrysler Pacifica Hybrid 2019-25")],
    CHRYSLER_PACIFICA_2018_HYBRID.specs,
  )
  CHRYSLER_PACIFICA_2018 = ChryslerPlatformConfig(
    [ChryslerCarDocs("Chrysler Pacifica 2017-18")],
    CHRYSLER_PACIFICA_2018_HYBRID.specs,
  )
  CHRYSLER_PACIFICA_2020 = ChryslerPlatformConfig(
    [
      ChryslerCarDocs("Chrysler Pacifica 2019-20"),
      ChryslerCarDocs("Chrysler Pacifica 2021-23", package="All"),
    ],
    CHRYSLER_PACIFICA_2018_HYBRID.specs,
  )

  # Dodge
  DODGE_DURANGO = ChryslerPlatformConfig(
    [ChryslerCarDocs("Dodge Durango 2020-21")],
    CHRYSLER_PACIFICA_2018_HYBRID.specs,
  )

  # Jeep
  JEEP_CHEROKEE_5TH_GEN = ChryslerPlatformConfig(
    [ChryslerCarDocs("Jeep Cherokee 2019-23")],
    ChryslerCarSpecs(mass=1747., wheelbase=2.70, steerRatio=17.0, minSteerSpeed=18.5),
    {Bus.pt: 'chrysler_cusw'},
  )
  JEEP_GRAND_CHEROKEE = ChryslerPlatformConfig(  # includes 2017 Trailhawk
    [ChryslerCarDocs("Jeep Grand Cherokee 2016-18", video="https://www.youtube.com/watch?v=eLR9o2JkuRk")],
    ChryslerCarSpecs(mass=1778., wheelbase=2.71, steerRatio=16.7),
  )

  JEEP_GRAND_CHEROKEE_2019 = ChryslerPlatformConfig(  # US 3.6 Pentastar; includes 2020 Trailhawk
    [ChryslerCarDocs("Jeep Grand Cherokee 2019-21")],
    # us_36_gas profile: Limited 4WD curb. Other 3.6 trims share 353 Nm.
    ChryslerCarSpecs(mass=2153., wheelbase=2.915, steerRatio=16.7),
  )
  JEEP_GRAND_CHEROKEE_2019_EU_CRD = ChryslerPlatformConfig(
    [ChryslerCarDocs("Jeep Grand Cherokee 3.0 CRD (Europe only) 2019-21")],
    # eu_crd_overland_air profile: Overland air Masse fahrbereit + OEM 570 Nm.
    ChryslerCarSpecs(mass=2522., wheelbase=2.915, steerRatio=16.7),
  )

  # Ram
  RAM_1500_5TH_GEN = ChryslerPlatformConfig(
    [ChryslerCarDocs("Ram 1500 2019-24", car_parts=CarParts.common([CarHarness.ram]))],
    ChryslerCarSpecs(mass=2493., wheelbase=3.88, steerRatio=16.3, minSteerSpeed=14.5),
    {Bus.pt: 'chrysler_ram_dt_generated'},
  )
  RAM_HD_5TH_GEN = ChryslerPlatformConfig(
    [
      ChryslerCarDocs("Ram 2500 2020-24", car_parts=CarParts.common([CarHarness.ram])),
      ChryslerCarDocs("Ram 3500 2019-22", car_parts=CarParts.common([CarHarness.ram])),
    ],
    ChryslerCarSpecs(mass=3405., wheelbase=3.785, steerRatio=15.61, minSteerSpeed=16.),
    {Bus.pt: 'chrysler_ram_hd_generated'},
  )


# WK2 2019-21 long helpers. Variant ceilings come from wk2 profiles; accel/FF from platform.
WK2_2019_ACCEL_MIN = -3.5
WK2_2019_ACCEL_MAX = 2.0
WK2_2019_TORQUE_MIN = -52.0
WK2_2019_ACC_DECEL_IDLE = 4.0
WK2_2019_STANDSTILL_DECEL = -2.0
WK2_2019_LONG_STEP = 1
WK2_2019_EU_DIESEL_ENGINE_FW = frozenset({b'68422857AD'})
WK2_2019_BRAKE_ENTER = -0.1
WK2_2019_BRAKE_EXIT = 0.1
WK2_2019_TORQUE_SPEED_BP = [0., 11., 17.]
WK2_2019_TORQUE_BASE_V = [55., 71., 124.]
WK2_2019_TORQUE_GAIN_V = [100., 130., 165.]

# Defined before CarControllerParams so fingerprint membership is available at import.
WK2_2019 = frozenset({CAR.JEEP_GRAND_CHEROKEE_2019, CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD})


class CarControllerParams:
  def __init__(self, CP):
    self.STEER_STEP = 2  # 50 Hz
    self.STEER_ERROR_MAX = 80
    # Longitudinal limits exist only for WK2 2019-21 alpha-long; other fingerprints leave these unset.
    if CP.carFingerprint in WK2_2019:
      from opendbc.car.chrysler.wk2 import long_limits_for
      limits = long_limits_for(CP)
      self.ACCEL_MIN = limits.accel_min
      self.ACCEL_MAX = limits.accel_max
      self.TORQUE_MIN = limits.torque_min
      self.TORQUE_MAX = limits.torque_max
      self.LONG_STEP = limits.long_step
    if CP.carFingerprint in RAM_HD:
      self.STEER_DELTA_UP = 14
      self.STEER_DELTA_DOWN = 14
      self.STEER_MAX = 361  # higher than this faults the EPS
    elif CP.carFingerprint in RAM_DT:
      self.STEER_DELTA_UP = 6
      self.STEER_DELTA_DOWN = 6
      self.STEER_MAX = 350
    elif CP.carFingerprint in CUSW_CARS:
      self.STEER_STEP = 1  # 100 Hz
      self.STEER_DELTA_UP = 4
      self.STEER_DELTA_DOWN = 4
      self.STEER_MAX = 250  # TODO: Some CUSW will go to 261, some not quite, exact boundaries not yet determined
    else:
      self.STEER_DELTA_UP = 3
      self.STEER_DELTA_DOWN = 3
      self.STEER_MAX = 261  # higher than this faults the EPS


STEER_THRESHOLD = 120

RAM_DT = {CAR.RAM_1500_5TH_GEN, }
RAM_HD = {CAR.RAM_HD_5TH_GEN, }
RAM_CARS = RAM_DT | RAM_HD
CUSW_CARS = {CAR.JEEP_CHEROKEE_5TH_GEN, }
PACIFICA_HYBRID_ECO_CARS = frozenset({
  CAR.CHRYSLER_PACIFICA_2018_HYBRID,
  CAR.CHRYSLER_PACIFICA_2019_HYBRID,
})


CHRYSLER_VERSION_REQUEST = bytes([uds.SERVICE_TYPE.READ_DATA_BY_IDENTIFIER]) + \
  p16(0xf132)
CHRYSLER_VERSION_RESPONSE = bytes([uds.SERVICE_TYPE.READ_DATA_BY_IDENTIFIER + 0x40]) + \
  p16(0xf132)

CHRYSLER_SOFTWARE_VERSION_REQUEST = bytes([uds.SERVICE_TYPE.READ_DATA_BY_IDENTIFIER]) + \
  p16(uds.DATA_IDENTIFIER_TYPE.SYSTEM_SUPPLIER_ECU_SOFTWARE_NUMBER)
CHRYSLER_SOFTWARE_VERSION_RESPONSE = bytes([uds.SERVICE_TYPE.READ_DATA_BY_IDENTIFIER + 0x40]) + \
  p16(uds.DATA_IDENTIFIER_TYPE.SYSTEM_SUPPLIER_ECU_SOFTWARE_NUMBER)

CHRYSLER_RX_OFFSET = -0x280

# Same ECUs the generic fuzzy match ignores: shared between models
FUZZY_EXCLUDE_ECUS = (Ecu.fwdCamera, Ecu.fwdRadar, Ecu.eps, Ecu.debug)


def match_fw_to_car_fuzzy(live_fw_versions, vin, offline_fw_versions) -> set[str]:
  """WK2 2019 is split by powertrain, so its chassis FW is unique to neither variant and the generic
  fuzzy match finds nothing. Match the WK2 family as one car, then pick the variant by engine FW."""
  candidates = defaultdict(set)
  for platform, fw_by_addr in offline_fw_versions.items():
    for (ecu, addr, sub_addr), fws in fw_by_addr.items():
      if ecu not in FUZZY_EXCLUDE_ECUS:
        for fw in fws:
          candidates[(addr, sub_addr, fw)].add("WK2" if platform in WK2_2019 else platform)

  matched_ecus = set()
  for (addr, sub_addr), versions in live_fw_versions.items():
    for fw in versions:
      found = candidates.get((addr, sub_addr, fw), set())
      if len(found) == 1:
        if found != {"WK2"}:
          return set()
        matched_ecus.add((addr, sub_addr))
  if len(matched_ecus) < 2:
    return set()

  # The variant needs an engine response; an unknown engine FW keeps the US platform, as before the EU CRD split
  eu_engine = {(addr, sub_addr): set(fws) for (ecu, addr, sub_addr), fws in
               offline_fw_versions[CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD].items() if ecu == Ecu.engine}
  us_engine = {(addr, sub_addr): set(fws) for (ecu, addr, sub_addr), fws in
               offline_fw_versions[CAR.JEEP_GRAND_CHEROKEE_2019].items() if ecu == Ecu.engine}
  engine_fw = {fw for key, versions in live_fw_versions.items() if key in eu_engine.keys() | us_engine.keys() for fw in versions}
  if not engine_fw:
    return set()
  eu_only = set().union(*eu_engine.values()) - set().union(*us_engine.values())
  eu_crd = bool(engine_fw & eu_only)
  return {CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD if eu_crd else CAR.JEEP_GRAND_CHEROKEE_2019}


FW_QUERY_CONFIG = FwQueryConfig(
  fw_version_regex=br"[A-Z0-9_]{10} ?",
  requests=[
    Request(
      [CHRYSLER_VERSION_REQUEST],
      [CHRYSLER_VERSION_RESPONSE],
      whitelist_ecus=[Ecu.abs, Ecu.eps, Ecu.srs, Ecu.fwdRadar, Ecu.combinationMeter],
      rx_offset=CHRYSLER_RX_OFFSET,
      bus=0,
    ),
    Request(
      [CHRYSLER_VERSION_REQUEST],
      [CHRYSLER_VERSION_RESPONSE],
      whitelist_ecus=[Ecu.abs, Ecu.hybrid, Ecu.engine, Ecu.transmission],
      bus=0,
    ),
    Request(
      [CHRYSLER_SOFTWARE_VERSION_REQUEST],
      [CHRYSLER_SOFTWARE_VERSION_RESPONSE],
      whitelist_ecus=[Ecu.engine, Ecu.transmission],
      bus=0,
    ),
  ],
  extra_ecus=[
    (Ecu.abs, 0x7e4, None),  # alt address for abs on hybrids, NOTE: not on all hybrid platforms
  ],
  match_fw_to_car_fuzzy=match_fw_to_car_fuzzy,
)

DBC = CAR.create_dbc_map()
