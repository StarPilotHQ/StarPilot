from dataclasses import dataclass, field
from enum import Enum, IntFlag
from opendbc.car import Bus, CarSpecs, DbcDict, PlatformConfig, Platforms
from opendbc.car.lateral import AngleSteeringLimitsVM
from opendbc.car.structs import CarParams, CarState
from opendbc.car.docs_definitions import CarDocs, CarFootnote, CarHarness, CarParts, Column, SupportType
from opendbc.car.fw_query_definitions import FwQueryConfig, Request, StdQueries

Ecu = CarParams.Ecu


class Footnote(Enum):
  HW_TYPE = CarFootnote(
    "Model year 2019 can have HW2.5 or HW3, and model years 2023 and 2024 can have HW3 or HW4, depending on build date and factory. " +
    "To check which hardware type your vehicle has, look for " +
    "<b>Autopilot computer</b> under <b>Software -> Additional Vehicle Information</b> on your vehicle's touchscreen. </br></br>" +
    "See <a href=\"https://www.notateslaapp.com/news/2173/how-to-check-if-your-tesla-has-hardware-4-ai4-or-hardware-3\">this page</a> for more information.",
    Column.MODEL)

  SETUP = CarFootnote(
    "See more setup details for <a href=\"https://github.com/commaai/openpilot/wiki/tesla\" target=\"_blank\">Tesla</a>.",
    Column.MAKE, setup_note=True)


@dataclass
class TeslaCarDocsHW3(CarDocs):
  package: str = "All"
  car_parts: CarParts = field(default_factory=CarParts.common([CarHarness.tesla_a]))
  footnotes: list[Enum] = field(default_factory=lambda: [Footnote.HW_TYPE, Footnote.SETUP])


@dataclass
class TeslaCarDocsHW4(CarDocs):
  package: str = "All"
  car_parts: CarParts = field(default_factory=CarParts.common([CarHarness.tesla_b]))
  footnotes: list[Enum] = field(default_factory=lambda: [Footnote.HW_TYPE, Footnote.SETUP])


@dataclass
class TeslaCarDocsHW4Gen2(CarDocs):
  package: str = "All"
  car_parts: CarParts = field(default_factory=CarParts.common([CarHarness.tesla_c]))
  footnotes: list[Enum] = field(default_factory=lambda: [Footnote.HW_TYPE, Footnote.SETUP])


@dataclass
class TeslaPlatformConfig(PlatformConfig):
  dbc_dict: DbcDict = field(default_factory=lambda: {Bus.party: 'tesla_model3_party'})


class CAR(Platforms):
  TESLA_MODEL_3 = TeslaPlatformConfig(
    [
      TeslaCarDocsHW3("Tesla Model 3 (with HW2.5) 2019"),
      TeslaCarDocsHW3("Tesla Model 3 (with HW3) 2019-23"),
      TeslaCarDocsHW4("Tesla Model 3 (with HW4) 2024-25"),
    ],
    CarSpecs(mass=1899., wheelbase=2.875, steerRatio=12.0),
    {Bus.party: 'tesla_model3_party', Bus.radar: 'tesla_radar_continental_generated'},
  )
  TESLA_MODEL_Y = TeslaPlatformConfig(
    [
      TeslaCarDocsHW3("Tesla Model Y (with HW3) 2020-24"),
      TeslaCarDocsHW4("Tesla Model Y (with HW4) 2023-25"),
      TeslaCarDocsHW4Gen2("Tesla Model Y (with HW4) 2026"),
    ],
    CarSpecs(mass=2072., wheelbase=2.890, steerRatio=12.0),
    {Bus.party: 'tesla_model3_party', Bus.radar: 'tesla_radar_continental_generated'},
  )
  TESLA_MODEL_X = TeslaPlatformConfig(
    [TeslaCarDocsHW4("Tesla Model X (with HW4) 2024")],
    CarSpecs(mass=2495., wheelbase=2.960, steerRatio=12.0),
  )

  TESLA_MODEL_S_PREAP = TeslaPlatformConfig(
    [CarDocs("Tesla Model S (Pre-AP) 2012-14", "All", support_type=SupportType.COMMUNITY, support_link="#community")],
    CarSpecs(mass=2100., wheelbase=2.960, steerRatio=15.0),
    {
      Bus.party: 'tesla_can',
      Bus.pt: 'tesla_can',
      Bus.chassis: 'tesla_can',
      Bus.radar: 'tesla_radar_bosch_generated',
    },
  )

  TESLA_MODEL_S_HW1 = TeslaPlatformConfig(
    [CarDocs("Tesla Model S (with HW1) 2014-16", "All", support_type=SupportType.COMMUNITY, support_link="#community")],
    CarSpecs(mass=2100., wheelbase=2.960, steerRatio=15.0),
    {
      Bus.chassis: 'tesla_can',
      Bus.party: 'tesla_can',
      Bus.pt: 'tesla_can',
      Bus.radar: 'tesla_radar_bosch_generated',
    },
  )

FW_QUERY_CONFIG = FwQueryConfig(
  # HW4.5 adds a ".E80." part: Y4OC.E80.003.07.0. The 2026+ Model Y (HW4 gen2) EPS answers only DID 0xF181, with a
  # binary application software id.
  fw_version_regex=br"(?:.+,[EYX]\d?[A-Z]*(?:\.[A-Z]\d+\.)?\d{3}\.\d+(?:\.\d+)?|1016704-00-HAA\x00{10}|\x10\x00A|\x01\x01[\x00-\xff]{17})",
  requests=[
    Request(
      [StdQueries.TESTER_PRESENT_REQUEST, StdQueries.SUPPLIER_SOFTWARE_VERSION_REQUEST],
      [StdQueries.TESTER_PRESENT_RESPONSE, StdQueries.SUPPLIER_SOFTWARE_VERSION_RESPONSE],
      bus=0,
    ),
    # The 2026+ Model Y (HW4 gen2) EPS doesn't answer 0xF195
    Request(
      [StdQueries.TESTER_PRESENT_REQUEST, StdQueries.UDS_VERSION_REQUEST],
      [StdQueries.TESTER_PRESENT_RESPONSE, StdQueries.UDS_VERSION_RESPONSE],
      bus=0,
    ),
  ]
)


class CANBUS:
  party = 0
  vehicle = 1
  autopilot_party = 2


GEAR_MAP = {
  "DI_GEAR_INVALID": CarState.GearShifter.unknown,
  "DI_GEAR_P": CarState.GearShifter.park,
  "DI_GEAR_R": CarState.GearShifter.reverse,
  "DI_GEAR_N": CarState.GearShifter.neutral,
  "DI_GEAR_D": CarState.GearShifter.drive,
  "DI_GEAR_SNA": CarState.GearShifter.unknown,
}


class CarControllerParams:
  ANGLE_LIMITS: AngleSteeringLimitsVM = AngleSteeringLimitsVM(
    # EPAS faults above this angle
    360,  # deg
    # limit angle rate to both prevent a fault and for low speed comfort (~12 mph rate down to 0 mph)
    MAX_ANGLE_RATE=5,  # deg/20ms frame, EPS faults at 12 at a standstill
  )

  STEER_STEP = 2  # Angle command is sent at 50 Hz
  ACCEL_MAX = 2.0    # m/s^2
  ACCEL_MIN = -3.48  # m/s^2
  JERK_LIMIT_MAX = 4.9  # m/s^3, ACC faults at 5.0
  JERK_LIMIT_MIN = -4.9  # m/s^3, ACC faults at 5.0


class TeslaSafetyFlags(IntFlag):
  LONG_CONTROL = 1
  HW1 = 16
  HW4_GEN2 = 4  # 2026+ Model Y: no UI_warning; only on a plain word (no AOL, co-op or speed sync)
  SCROLL_SPEED_SYNC = 4096  # 2048 is the ordinary AOL word
  COOP_STEERING = 256
  AOL_SCREEN_BUTTON = 512
  AOL_SCREEN_DISENGAGE_ON_BRAKE = 1024

  # deprecated flags
  DAS_STEERING_3_BIT_DEPRECATED = 2


class TeslaFlags(IntFlag):
  LONG_CONTROL = 1
  HAS_VEHICLE_BUS = 8
  AOL_SCREEN_BUTTON = 16
  # Vehicle bus tapped and no right stalk (SCCM_rightStalk, 0x229) on it: a stalkless Model 3 (Highland). Cancel is
  # then taken from the Tesla's own DAS_control (Curtis Jenkins, via dzid26). Never set without the vehicle bus.
  STALKLESS = 32
  # 2026+ Model Y (HW4 gen2, lukasloetkolben): DAS_status moved from 0x39b to 0x399, UI_warning (0x311) is gone and
  # DAS_settings is on the party bus. StarPilot's co-op steering, screen AOL and speed sync are not offered on it yet.
  HW4_GEN2 = 64
  # its blinkers and driver buckle are only on the vehicle bus, which needs its CAN lines tapped
  HW4_GEN2_VEHICLE_BUS = 128

  # deprecated flags
  # no longer set: stock Autosteer is read from DAS_status, which the cars without DAS_settings send too
  MISSING_DAS_SETTINGS = 4
  # old 2-bit FW is now dashcammed
  DAS_STEERING_3_BIT_DEPRECATED = 2


DBC = CAR.create_dbc_map()

STEER_THRESHOLD = 1

STEER_DISENGAGE_THRESHOLD = 5.0
