from opendbc.car import CanBusBase
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.honda.values import CAR, HondaFlags, CarControllerParams

# CAN bus layout with relay
# 0 = ACC-CAN - radar side
# 1 = F-CAN B - powertrain
# 2 = ACC-CAN - camera side
# 3 = F-CAN A - OBDII port


class CanBus(CanBusBase):
  def __init__(self, CP=None, fingerprint=None) -> None:
    # use fingerprint if specified
    super().__init__(CP if fingerprint is None else None, fingerprint)

    # powertrain bus is split instead of radar on radarless and CAN FD Bosch
    if CP is not None and CP.flags & HondaFlags.BOSCH and not (CP.flags & (HondaFlags.BOSCH_RADARLESS | HondaFlags.BOSCH_CANFD)):
      self._pt, self._radar = self.offset + 1, self.offset
      # normally steering commands are sent to radar, which forwards them to powertrain bus
      # when radar is disabled, steering commands are sent directly to powertrain bus
      self._lkas = self._pt if CP.openpilotLongitudinalControl else self._radar
    else:
      self._pt, self._radar, self._lkas = self.offset, self.offset + 1, self.offset

  @property
  def pt(self) -> int:
    return self._pt

  @property
  def radar(self) -> int:
    return self._radar

  @property
  def camera(self) -> int:
    return self.offset + 2

  @property
  def lkas(self) -> int:
    return self._lkas

  # B-CAN is forwarded to ACC-CAN radar side (CAN 0 on fake ethernet port)
  @property
  def body(self) -> int:
    return self.offset


def create_brake_command(packer, CAN, apply_brake, pump_on, pcm_override, pcm_cancel_cmd, fcw, stock_brake, *, hybrid=False):
  # TODO: do we loose pressure if we keep pump off for long?
  brakelights = apply_brake > 0
  brake_rq = apply_brake > 0
  pcm_fault_cmd = False

  values = {
    "CRUISE_OVERRIDE": pcm_override,
    "CRUISE_FAULT_CMD": pcm_fault_cmd,
    "CRUISE_CANCEL_CMD": pcm_cancel_cmd,
    "COMPUTER_BRAKE_REQUEST": brake_rq,
    "SET_ME_1": 1,
    "BRAKE_LIGHTS": brakelights,
    "CHIME": stock_brake["CHIME"] if fcw else 0,  # send the chime for stock fcw
    "FCW": fcw << 1,  # TODO: Why are there two bits for fcw?
    "AEB_REQ_1": 0,
    "AEB_REQ_2": 0,
    "AEB_STATUS": 0,
  }
  if hybrid:
    values.update(COMPUTER_BRAKE_HYBRID=apply_brake, BRAKE_PUMP_REQUEST_HYBRID=brake_rq)
  else:
    values.update(COMPUTER_BRAKE=apply_brake, BRAKE_PUMP_REQUEST=pump_on)
  return packer.make_can_msg("BRAKE_COMMAND", CAN.pt, values)


def create_acc_commands(packer, CAN, enabled, active, accel, gas, stopping_counter, CP, gas_force=None, braking=None):
  commands = []
  min_gas_accel = CarControllerParams.BOSCH_GAS_LOOKUP_BP[0]

  control_on = 5 if enabled else 0
  if gas_force is None:
    gas_force = accel
  if braking is None:
    braking = gas_force < min_gas_accel
  braking = int(active and braking)
  gas_command = gas if active and gas_force > min_gas_accel and not braking else -30000
  accel_command = accel if active else 0
  standstill = 1 if active and stopping_counter > 0 else 0
  standstill_release = 1 if active and stopping_counter == 0 else 0

  # common ACC_CONTROL values
  acc_control_values = {
    'ACCEL_COMMAND': accel_command,
    'STANDSTILL': standstill,
  }

  if CP.flags & HondaFlags.BOSCH_RADARLESS:
    idle_stop = stopping_counter > 200  # allow idle stop after 4 seconds (50 Hz)
    if CP.carFingerprint == CAR.HONDA_CIVIC_2022 and CP.flags & HondaFlags.HYBRID:
      # The Civic Hybrid uses this bit to assist active deceleration.
      idle_stop = enabled and braking and accel_command < 0.0
    acc_control_values.update({
      "CONTROL_ON": enabled,
      "IDLESTOP_ALLOW": idle_stop,
    })
  else:
    acc_control_values.update({
      # setting CONTROL_ON causes car to set POWERTRAIN_DATA->ACC_STATUS = 1
      "CONTROL_ON": control_on,
      "GAS_COMMAND": gas_command,  # used for gas
      "BRAKE_LIGHTS": braking,
      "BRAKE_REQUEST": braking,
      "STANDSTILL_RELEASE": standstill_release,
    })
    acc_control_on_values = {
      "SET_TO_3": 0x03,
      "CONTROL_ON": enabled,
      "SET_TO_FF": 0xff,
      "SET_TO_75": 0x75,
      "SET_TO_30": 0x30,
    }
    commands.append(packer.make_can_msg("ACC_CONTROL_ON", CAN.pt, acc_control_on_values))

  commands.append(packer.make_can_msg("ACC_CONTROL", CAN.pt, acc_control_values))
  return commands


def create_steering_control(packer, CAN, apply_torque, lkas_active, tja_control, angle_arm=None):
  # angle_arm (Accord angle-loop EPS only): STEER_TORQUE is the angle setpoint, sent with the request off too, and
  # STEER_CONTROL_ARM carries the arm the EPS lane requires.  None = the torque frame, unchanged.
  values = {
    "STEER_TORQUE": apply_torque if (lkas_active or angle_arm is not None) else 0,
    "STEER_TORQUE_REQUEST": lkas_active,
  }
  if angle_arm is not None:
    values["STEER_CONTROL_ARM"] = angle_arm

  if tja_control:
    values["STEER_DOWN_TO_ZERO"] = lkas_active

  return packer.make_can_msg("STEERING_CONTROL", CAN.lkas, values)


def create_bosch_supplemental_1(packer, CAN):
  # non-active params
  values = {
    "SET_ME_X04": 0x04,
    "SET_ME_X80": 0x80,
    "SET_ME_X10": 0x10,
  }
  return packer.make_can_msg("BOSCH_SUPPLEMENTAL_1", CAN.lkas, values)


def create_acc_hud(packer, bus, CP, enabled, pcm_speed, pcm_accel, hud_control, hud_v_cruise, is_metric, acc_hud):
  acc_hud_values = {
    'CRUISE_SPEED': hud_v_cruise,
    'ENABLE_MINI_CAR': 1 if enabled else 0,
    # only moves the lead car without ACC_ON
    'HUD_DISTANCE': hud_control.leadDistanceBars,  # wraps to 0 at 4 bars
    'IMPERIAL_UNIT': int(not is_metric),
    'HUD_LEAD': 2 if enabled and hud_control.leadVisible else 1 if enabled else 0,
    'SET_ME_X01_2': 1,
  }

  if CP.flags & HondaFlags.BOSCH_CANFD:
    # CAN FD radar look-alike (openpilot longitudinal only): stock raises these while engaged with a lead or
    # while not asking for acceleration
    set_me_x01 = int(enabled and (bool(acc_hud_values['HUD_LEAD']) or (pcm_accel < 0.2)))
    acc_hud_values['SET_ME_X01'] = set_me_x01
    acc_hud_values['SET_ME_X01_2'] = set_me_x01

  if CP.flags & HondaFlags.BOSCH_CANFD:
    acc_hud_values['ACC_ON'] = int(enabled)
    acc_hud_values['FCM_OFF'] = 0
    acc_hud_values['FCM_OFF_2'] = 0
  elif CP.flags & HondaFlags.BOSCH:
    acc_hud_values['ACC_ON'] = int(enabled)
    acc_hud_values['FCM_OFF'] = 1
    acc_hud_values['FCM_OFF_2'] = 1
  else:
    # Shows the distance bars, TODO: stock camera shows updates temporarily while disabled
    acc_hud_values['ACC_ON'] = int(enabled)
    acc_hud_values['PCM_SPEED'] = pcm_speed * CV.MS_TO_KPH
    acc_hud_values['PCM_GAS'] = pcm_accel
    acc_hud_values['SET_ME_X01'] = 1
    acc_hud_values['FCM_OFF'] = acc_hud['FCM_OFF']
    acc_hud_values['FCM_OFF_2'] = acc_hud['FCM_OFF_2']
    acc_hud_values['FCM_PROBLEM'] = acc_hud['FCM_PROBLEM']
    acc_hud_values['ICONS'] = acc_hud['ICONS']

  return packer.make_can_msg("ACC_HUD", bus, acc_hud_values)


def create_lkas_hud(packer, bus, CP, hud_control, lat_active, steering_available, alert_steer_required, lkas_hud):
  commands = []
  # Classic/radarless AOL can steer while normal engagement is off.
  # Keep the upstream CAN-FD indication and ALT_RADAR overrides below.
  lanes_visible = bool(hud_control.lanesVisible or (lat_active and not (CP.flags & HondaFlags.BOSCH_CANFD)))
  if CP.carFingerprint == CAR.HONDA_ACCORD_11G:
    # Accord 11G: the dash lanes follow openpilot's steering itself, so they light with Always On Lateral while
    # cruise is not engaged and go out when the LKAS button pauses steering while engaged.
    lanes_visible = bool(lat_active)

  lkas_hud_values = {
    'LKAS_READY': 1,
    'LKAS_STATE_CHANGE': 1,
    'STEERING_REQUIRED': alert_steer_required,
    'SOLID_LANES': lanes_visible,
    'BEEP': 0,
  }

  if CP.flags & (HondaFlags.BOSCH_RADARLESS | HondaFlags.BOSCH_CANFD):
    lkas_hud_values['LANE_LINES'] = 3
    lkas_hud_values['DASHED_LANES'] = lanes_visible

    # car likely needs to see LKAS_PROBLEM fall within a specific time frame, so forward from camera
    # TODO: needed for Bosch CAN FD?
    if CP.flags & HondaFlags.BOSCH_RADARLESS:
      lkas_hud_values['LKAS_PROBLEM'] = lkas_hud['LKAS_PROBLEM']

  if not (CP.flags & HondaFlags.BOSCH_EXT_HUD):
    lkas_hud_values['RDM_OFF'] = 1
    lkas_hud_values['LANE_ASSIST_BEEP_OFF'] = 1

  # New HUD concept for selected Bosch cars, overwrites some of the above
  # TODO: make global across all Honda if feedback is favorable
  if CP.flags & HondaFlags.BOSCH_ALT_RADAR:
    lkas_hud_values['DASHED_LANES'] = steering_available
    lkas_hud_values['SOLID_LANES'] = lat_active

  if CP.flags & HondaFlags.BOSCH_EXT_HUD and not CP.openpilotLongitudinalControl:
    commands.append(packer.make_can_msg('LKAS_HUD_A', bus, lkas_hud_values))
    commands.append(packer.make_can_msg('LKAS_HUD_B', bus, lkas_hud_values))
  else:
    commands.append(packer.make_can_msg('LKAS_HUD', bus, lkas_hud_values))

  return commands


def create_radar_hud(packer, bus):
  radar_hud_values = {
    'CMBS_OFF': 0x01,
    'SET_TO_1': 0x01,
  }

  return packer.make_can_msg('RADAR_HUD', bus, radar_hud_values)


def create_legacy_brake_command(packer, bus):
  return packer.make_can_msg("LEGACY_BRAKE_COMMAND", bus, {})


def spam_buttons_command(packer, CAN, button_val, CP, *, cruise_setting=0, ambient_light=None, bus=None):
  values = {
    'CRUISE_BUTTONS': button_val,
    'CRUISE_SETTING': cruise_setting,
  }
  # send buttons to camera on radarless (camera does ACC) cars
  if ambient_light is not None:
    values["AMBIENT_LIGHT_MAYBE"] = ambient_light
  if bus is None:
    bus = CAN.camera if CP.flags & HondaFlags.BOSCH_RADARLESS else CAN.pt
  return packer.make_can_msg("SCM_BUTTONS", bus, values)


# Bosch CAN FD radar look-alikes, sent only while the radar is disabled for openpilot longitudinal

def create_radar_hud_canfd(packer, bus, acc, acc_pulse=False):
  values = {
    # The stock radar only raises this bit in short (~2-6 s) bursts right after ACC engages/resumes,
    # then drops it for the rest of the drive; it is never held for a whole engagement.
    'CMBS_ENABLED_MAYBE': 1 if (acc and acc_pulse) else 0,
    'ACC_ON': acc,
    'SET_ME_X01': 0x01,
    'SET_ME_X01_2': 0x01,
  }
  return packer.make_can_msg("RADAR_HUD_CANFD", bus, values)


def create_canfd_supplemental(packer, bus):
  values = {
    'SET_ME_X01': 0x01,
    'SET_ME_X41': 0x41,
  }
  return packer.make_can_msg("BOSCH_SUPPLEMENTAL_CANFD", bus, values)


def create_canfd_5hz_radar_messages(packer, bus, radar_ref_cntr, lane_path_length=6, left_lane=0, right_lane=0):
  commands = []

  radar_lead_values = {
    'CNTR_REF': radar_ref_cntr,
    'SET_ME_X01': 0x01,
    # stock radar transmits a constant 140 here (confirmed from logs); 120 causes a camera mismatch
    'TARGET_SPEED_MAYBE': 140,
    # stock: per-side lane-line detection status (3 = line present, 0 = none), in lockstep with the
    # camera's LKAS_HUD LANE_LINES bits; the dash does not draw lane lines while both are 0.
    'LEFT_LANE': left_lane,
    'RIGHT_LANE': right_lane,
    # stock: number of valid points in the current LANE_PATH sweep (6 = idle). The dash cross-checks
    # this against the path's in-band 2047 terminator; a mismatch suppresses the lane-line rendering.
    'LANE_PATH_LENGTH': lane_path_length,
  }
  commands.append(packer.make_can_msg('RADAR_LEAD', bus, radar_lead_values))

  radar_lead2_values = {
    'SET_ME_X88': 136,
    'SET_ME_X78': 120,
    'LEAD_DISTANCE_MAYBE': 0,
  }
  commands.append(packer.make_can_msg('RADAR_LEAD2', bus, radar_lead2_values))

  return commands


# Extended addresses whose checksum adds 10 instead of 3: the radarless camera/HUD messages and the
# Bosch CAN FD radar look-alikes (LANE_PATH, HUD_OBJECTS, RADAR_LEAD2, RADAR_LEAD, BOSCH_SUPPLEMENTAL_CANFD)
HIGH_EXTENDED_CHECKSUM_ADDRS = frozenset((0x6CD5554, 0x6CD5557, 0xF31AA54,
                                          0x6CD5558, 0x6CD5559, 0xF31AA52, 0xF31AA5C, 0x1A45AA4E))


def honda_checksum(address: int, sig, d: bytearray) -> int:
  s = 0
  extended = address > 0x7FF
  addr = address
  while addr:
    s += addr & 0xF
    addr >>= 4
  for i in range(len(d)):
    x = d[i]
    if i == len(d) - 1:
      x >>= 4
    s += (x & 0xF) + (x >> 4)
  s = 8 - s
  if extended:
    s += 10 if address in HIGH_EXTENDED_CHECKSUM_ADDRS else 3
  return s & 0xF
