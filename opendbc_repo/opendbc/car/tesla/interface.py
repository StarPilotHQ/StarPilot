from opendbc.car import Bus, get_safety_config, structs
from opendbc.car.interfaces import CarInterfaceBase
from opendbc.car.tesla.carcontroller import CarController
from opendbc.car.tesla.carstate import CarState
from opendbc.car.tesla.preap.stock import get_stock_params
from opendbc.car.tesla.hw1 import get_hw1_params
from opendbc.car.tesla.values import TeslaSafetyFlags, TeslaFlags, CANBUS, CAR, DBC
from opendbc.car.tesla.radar_interface import RadarInterface, RADAR_START_ADDR


class CarInterface(CarInterfaceBase):
  CarState = CarState
  CarController = CarController
  RadarInterface = RadarInterface

  def update(self, can_packets):
    if self.CC is not None and self.CC.speed_sync is not None:
      self.CC.speed_sync.observe(can_packets)
    return super().update(can_packets)

  @staticmethod
  def _get_params(ret: structs.CarParams, candidate, fingerprint, car_fw, alpha_long, is_release, docs) -> structs.CarParams:
    ret.brand = "tesla"
    if candidate == CAR.TESLA_MODEL_S_PREAP:
      return get_stock_params(ret)
    if candidate == CAR.TESLA_MODEL_S_HW1:
      return get_hw1_params(ret, fingerprint, alpha_long)

    ret.flags &= ~int(TeslaFlags.HAS_VEHICLE_BUS | TeslaFlags.AOL_SCREEN_BUTTON | TeslaFlags.STALKLESS |
                      TeslaFlags.HW4_GEN2 | TeslaFlags.HW4_GEN2_VEHICLE_BUS)
    ret.safetyConfigs = [get_safety_config(structs.CarParams.SafetyModel.tesla)]

    if candidate in (CAR.TESLA_MODEL_3, CAR.TESLA_MODEL_Y) and fingerprint[CANBUS.vehicle].get(0x3DF) == 8:
      ret.flags |= TeslaFlags.HAS_VEHICLE_BUS.value
      # Only a tapped vehicle bus can show that there is no stalk; a stalk car's DAS also sends cancel (13) on brake,
      # stalk and accelerator presses with cruise off, which must never reach Always On Lateral.
      if candidate == CAR.TESLA_MODEL_3 and 0x229 not in fingerprint[CANBUS.vehicle]:
        ret.flags |= TeslaFlags.STALKLESS.value

    ret.steerLimitTimer = 0.4
    ret.steerActuatorDelay = 0.1
    ret.steerAtStandstill = True

    ret.steerControlType = structs.CarParams.SteerControlType.angle

    # 2026+ Model Y (HW4 gen2, lukasloetkolben): DAS_status is at 0x399 instead of 0x39b, UI_warning (blinkers, buckle
    # switch & doors) isn't sent at all, and DAS_settings is on the party bus
    if candidate == CAR.TESLA_MODEL_Y and 0x399 in fingerprint[CANBUS.autopilot_party]:
      ret.flags |= TeslaFlags.HW4_GEN2.value
      ret.safetyConfigs[0].safetyParam |= TeslaSafetyFlags.HW4_GEN2.value
      # VCFRONT_lighting (blinkers) and VCFRONT_vehicleStatus (seatbelt) are only on the vehicle bus
      if 0x3F5 in fingerprint[CANBUS.vehicle]:
        ret.flags |= TeslaFlags.HW4_GEN2_VEHICLE_BUS.value

    # Radar support is intended to work for:
    # - Tesla Model 3 vehicles built approximately mid-2017 through early-2021
    # - Tesla Model Y vehicles built approximately mid-2020 through early-2021
    # - Vehicles equipped with the Continental ARS4-B radar (used on HW2 / HW2.5 / early HW3)
    # - Radar CAN lines must be tapped and connected to CAN bus 1 (normally not used for tesla vehicles)
    # On HW4 gen2 the vehicle bus is tapped into bus 1 and carries an unrelated RADAR_START_ADDR
    ret.radarUnavailable = (bool(ret.flags & TeslaFlags.HW4_GEN2) or RADAR_START_ADDR not in fingerprint[1] or
                            Bus.radar not in DBC[candidate])

    ret.alphaLongitudinalAvailable = True
    if alpha_long:
      ret.openpilotLongitudinalControl = True
      ret.safetyConfigs[0].safetyParam |= TeslaSafetyFlags.LONG_CONTROL.value

    # Tesla expanded DAS_steeringControl->DAS_steeringControlType to 3 bits: first in the FSD 14 builds for HW4 around 10-26-2025,
    # then in the other HW4 builds around 03-02-2026, and for HW3 and HW2.5 with 2026.8.6 around 04-03-2026.
    # The values were pushed to the right by 1 bit and kept the same definitions, plus 4 = FSD was added.
    # These messages are only sent by the 3-bit firmware:
    # - HW3/HW4: DAS_redundantBrakingControl (0x489)
    # - HW2.5/HW3/HW4: DI_autonomyHealth (0x054)
    das_steering_3_bit = 0x489 in fingerprint[CANBUS.autopilot_party] or 0x054 in fingerprint[CANBUS.party]

    # Model X was dashcam-only pending a signal for stock Autosteer (it has no DAS_settings); invalidLkasSetting now
    # comes from DAS_status.DAS_autopilotState, which it sends (sunnypilot/opendbc#258 lifted it there too).
    ret.dashcamOnly = not das_steering_3_bit and not docs  # the car's software needs to be updated

    return ret
