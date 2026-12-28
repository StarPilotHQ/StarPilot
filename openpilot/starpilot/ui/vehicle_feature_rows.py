"""Rows shown on the vehicle settings page."""
from dataclasses import replace

from openpilot.starpilot.car.hyundai import software_cruise_settings as hyundai_software_cruise, stock_slc_settings
from openpilot.starpilot.car.subaru import software_cruise_settings as subaru_software_cruise
from openpilot.starpilot.car.volvo import vehicle_settings as volvo_vehicle_settings
from openpilot.starpilot.ui.feature_settings_state import FeaturePage, FeatureRow, SettingLevel
from openpilot.starpilot.car.volkswagen.preferences import MUTE_CLUSTER_TAKEOVER
from openpilot.starpilot.ui.ford_rear_fog_feature import FordRearFogFeature


def vehicle_rows(self, *, parked, configurable, system_long) -> list[FeatureRow]:
  from openpilot.starpilot.car.hyundai.settings import aeb_icon_key
  rows = list(self._alpha_long_rows(parked))
  if key := aeb_icon_key(self.vehicle_params()):
    rows.append(self._bool_row(key, "Hide AEB Off Icon", parked and self.authority("parked_preferences"),
                               "Hides the orange icon after restart. Automatic emergency braking remains disabled with Alpha Long."))
  cluster_capability = self._honda_cluster_capability()
  if cluster_capability is not None:
    from opendbc.car.honda.cluster_profile import CLUSTER_KEY
    row = self._bool_row(CLUSTER_KEY, "Honda Instrument Cluster",
                         configurable and parked and self.authority("parked_preferences"),
                         "Show StarPilot’s lane lines and lead car on the instrument cluster. Applies after restarting.")
    rows.append(replace(row, available=row.available and self._readable(CLUSTER_KEY), capability=cluster_capability))
  from openpilot.starpilot.longitudinal.drive_mode import capable as drive_mode_capable
  if drive_mode_capable(self.vehicle_params()):
    match_enabled, _, _ = self._value("DriveModeProfiles")
    rows.append(self._bool_row("DriveModeProfiles", "Match Drive Mode", configurable and system_long,
                               reason="Eco, Normal and Sport select Eco, Standard and Sport+ acceleration with Eco, " +
                                      "Standard and Sport deceleration, replacing the selected profiles below. Traffic Mode is unchanged."))
    if match_enabled == "1":
      rows.append(self._bool_row("DriveModeAcceleration", "Match Acceleration", configurable and system_long,
                                 reason="Eco, Normal and Sport select Eco, Standard and Sport+ acceleration."))
      rows.append(self._bool_row("DriveModeDeceleration", "Match Deceleration", configurable and system_long,
                                 reason="Eco, Normal and Sport select Eco, Standard and Sport deceleration."))
  rows.extend(FordRearFogFeature(self).rows(parked))
  capability = self._auto_hold_capability()
  allowed = configurable and capability is not None and self.authority("vehicle")
  row = self._bool_row("ToyotaAutoHold", "Automatic Brake Hold", allowed,
                       "Hold the brake for over one second at a complete stop with cruise main on and cruise disengaged. " +
                       "Holds until you press the gas; normal cruise stop-and-go is unchanged. Applies after the next startup.")
  rows.extend([replace(row, available=row.available and self._readable("ToyotaAutoHold"), capability=capability)] if capability is not None else [])
  nav_head = self._nav_head_capability()
  if nav_head is not None:
    row = self._bool_row("NavHeadDisplay", "Nav Head Display", parked and self.authority("parked_preferences"),
                         "Show the predicted navigation path in cyan. Display only. Applies next drive.")
    rows.append(replace(row, available=row.available and self._readable("NavHeadDisplay"), capability=nav_head))
  nav_model = self._nav_model_capability()
  if nav_model is not None:
    row = self._bool_row("NavModelInputs", "Experimental Navigation", parked and self.authority("parked_preferences"),
                         "Show navigation driving models and their maps, and give those models your route and next turn. " +
                         "Changes steering and speed with those models only. Needs an external GPU. Applies next drive.")
    rows.append(replace(row, available=row.available and self._readable("NavModelInputs"), capability=nav_model))
    if self._value("NavModelInputs")[0] == "1":
      row = self._bool_row("NavModelTurnCommand", "Navigation Model Turn Command", parked and self.authority("parked_preferences"),
                           "Also give the model the next turn and its distance. " +
                           "It slows more for turns with it. Off gives the route map only. Applies next drive.")
      rows.append(replace(row, available=row.available and self._readable("NavModelTurnCommand"), capability=nav_model))
  auto_drive = self._nav_auto_drive_capability()
  if auto_drive is not None:
    row = self._bool_row("NavAutoDrive", "Nav Auto Drive", parked and self.authority("parked_preferences"),
                         "With a route set, steer through its turns, forks and exits, slow for them and prompt the lane to take. " +
                         "Lane requests need blind spot sensors. Applies next drive.")
    rows.append(replace(row, available=row.available and self._readable("NavAutoDrive"), capability=auto_drive))
  gap_capability = self._toyota_dash_gap_capability()
  if gap_capability is not None:
    row = self._bool_row("ToyotaDashDistanceSync", "Match Toyota Dash Distance", configurable and parked and self.authority("parked_preferences"),
                         "Use the factory distance button to select your StarPilot driving personality. Applies after the next startup.")
    rows.append(replace(row, available=row.available and self._readable("ToyotaDashDistanceSync"), capability=gap_capability))
  far_capability = self._far_lead_capability()
  if far_capability is not None:
    row = self._bool_row(far_capability[-1], "Early Radar Lead (Experimental)", configurable and parked and self.authority("parked_preferences"),
                         "Let StarPilot slow for moving vehicles ahead before camera confirmation at highway speeds. " +
                         "False detections can cause unexpected braking. Inactive with vision-only ACC. Applies next drive.")
    rows.append(replace(row, available=row.available and self._readable(row.key), capability=far_capability))
  bsm_capability = self._enhanced_bsm_capability()
  if bsm_capability is not None:
    row = self._bool_row("ToyotaEnhancedBsm", "Enhanced Blind Spot Monitoring",
                         configurable and parked and self.authority("vehicle") and self.authority("parked_preferences"),
                         "Read compatible Prius blind-spot sensors while driving. Applies after the next startup.")
    rows.append(replace(row, available=row.available and self._readable("ToyotaEnhancedBsm"), capability=bsm_capability))
  sng_capability = self._toyota_sng_capability()
  if sng_capability is not None:
    row = self._bool_row("SNGHack", "Stop-and-Go Hack",
                         configurable and parked and self.authority("parked_preferences"),
                         "Automatic resume for Toyota/Lexus vehicles without factory stop-and-go. Applies after the next startup.")
    rows.append(replace(row, available=row.available and self._readable("SNGHack"), capability=sng_capability))
  mqb_cluster = self._mqb_cluster_takeover_capability()
  if mqb_cluster is not None:
    row = self._bool_row(MUTE_CLUSTER_TAKEOVER, "Mute Cluster Takeover Chime",
                         configurable and parked and self.authority("vehicle") and self.authority("parked_preferences"),
                         "Hides StarPilot’s takeover message and chime in the instrument cluster. " +
                         "StarPilot’s device alerts stay active. Applies after the next startup.")
    rows.append(replace(row, available=row.available and self._readable(MUTE_CLUSTER_TAKEOVER), capability=mqb_cluster))
  jeep_capability = self._jeep_hold_capability()
  if jeep_capability is not None:
    row = self._bool_row("JeepBrakeHold", "Jeep Brake Hold",
                         configurable and parked and self.authority("vehicle") and self.authority("parked_preferences"),
                         "Retains a cruise-controlled stop until you press a pedal or cancel cruise. Applies after the next startup")
    rows.append(replace(row, available=row.available and self._readable("JeepBrakeHold"), capability=jeep_capability))
  pacifica_eco_capability = self._pacifica_eco_capability()
  if pacifica_eco_capability is not None:
    from opendbc.car.chrysler.pacifica_eco import PACIFICA_HYBRID_ECO_MAX_MPH, PACIFICA_HYBRID_ECO_MIN_MPH
    value, raw, valid = self._value("PacificaHybridEcoMaxFutureSpeed")
    readable = self._readable("PacificaHybridEcoMaxFutureSpeed")
    valid_values = ("0", *(str(v) for v in range(PACIFICA_HYBRID_ECO_MIN_MPH, PACIFICA_HYBRID_ECO_MAX_MPH + 1)))
    valid_choice = valid and readable and value in valid_values
    allowed = configurable and parked and self.authority("parked_preferences")
    enabled = valid_choice and value != "0"
    rows.append(FeatureRow(
      "PacificaHybridEcoEnabled",
      "Hybrid Eco Mode",
      ("On" if enabled else "Off") if valid_choice else "Invalid saved value",
      raw,
      ("Off", "On") if valid_choice else (),
      available=allowed and readable,
      default_value="Off",
      repair_value="" if valid_choice else "Off",
      vehicle_fingerprint=self.vehicle_fingerprint(),
      capability=pacifica_eco_capability,
      reason="Invalid saved value" if not valid_choice else
             "Gradually paces stock ACC set speed ahead of current speed to avoid engine kick-on. Applies after the next startup."
             if allowed else "Unavailable with the current vehicle or feature settings",
    ))
    if enabled:
      rows.append(FeatureRow(
        "PacificaHybridEcoMaxFutureSpeed",
        "Eco ACC Speed Cap",
        value,
        raw,
        step=1.0,
        minimum=float(PACIFICA_HYBRID_ECO_MIN_MPH),
        maximum=float(PACIFICA_HYBRID_ECO_MAX_MPH),
        unit="mph",
        available=allowed and readable,
        default_value="4",
        vehicle_fingerprint=self.vehicle_fingerprint(),
        capability=pacifica_eco_capability,
        presets=(("2", "2 mph"), ("4", "4 mph"), ("7", "7 mph")),
        reason="Maximum mph stock ACC set speed stays ahead of current speed. Applies after the next startup."
               if allowed else "Unavailable with the current vehicle or feature settings",
      ))
  rows.extend(self.tesla_screen.rows(parked))
  rows.extend(self.tesla_coop.rows(parked))
  rows.extend(self.gm_cancel_remap.rows(parked))

  rows.extend(self.preap_radar.page_rows(FeaturePage.VEHICLE))
  rows.extend(self.subaru_smoothing.rows(parked))
  rows.extend(self.gm_tune.rows(parked))
  rows.extend(self.gm_truck.rows(parked))
  rows.extend(self.gm_ev_preset.rows(parked))
  rows.extend(self.volt_radar.rows())
  rows.extend(self.panda_wake.rows(parked))
  pedal_capability = self._pedal_setup_capability()
  if pedal_capability is not None:
    from opendbc.car.gm.values import GMFlags
    detected = bool(pedal_capability[2] & GMFlags.PEDAL_LONG)
    active = detected and pedal_capability[5] and not (pedal_capability[3] or pedal_capability[4])
    value = "Automatic" if active else "Detected, inactive" if detected else "Not detected"
    reason = ("StarPilot speed control is off in this configuration" if detected and not active else
              "Activates automatically with a supported connected interceptor")
    rows.append(FeatureRow("GMPedalLongitudinal", "Pedal Speed Control", value,
                           available=False, reason=reason,
                           capability=pedal_capability))
  bolt_capability = self._bolt_disable_capability()
  if bolt_capability is not None:
    toyota_factory_acc = bolt_capability[1] == "toyota"
    row = self._bool_row("DisableOpenpilotLongitudinal", "Use Factory ACC" if toyota_factory_acc else "Disable StarPilot Speed Control",
                         parked and self.authority("parked_preferences"),
                         "Turn this on to use your car's factory adaptive cruise instead of StarPilot's" if toyota_factory_acc else
                         "StarPilot does not control speed in this mode. Steering remains available after the next startup", level=SettingLevel.ADVANCED)
    if self._vw_alpha_off():
      row = replace(row, value="On", available=False,
                    reason="Speed control is off in driving settings. Enable Alpha Longitudinal there to restore it")
    if bolt_capability[-1] == (("noOutput", 0),):
      row = replace(row, reason="Factory camera not detected. Turn this setting off and restart to restore StarPilot speed control.")
    rows.append(replace(row, available=row.available and self._readable("DisableOpenpilotLongitudinal"),
                        capability=bolt_capability))
  from openpilot.starpilot.car.hyundai.kona_radar_test import capability as kona_radar_capability
  kona_radar = kona_radar_capability(self)
  if kona_radar is not None:
    row = self._bool_row("KonaRadarTesting", "Radar Testing", parked and self.authority("parked_preferences"),
                         "Logs radar and cruise traffic after restart. Keep the vehicle parked. StarPilot steering and speed control stay off.")
    rows.append(replace(row, available=row.available and self._readable("KonaRadarTesting"), capability=kona_radar))
  from openpilot.starpilot.car.hyundai.wind_parked_test import capability as wind_test_capability
  wind_test = wind_test_capability(self)
  if wind_test is not None:
    row = self._bool_row("KonaRadarTesting", "Alpha Long Startup Test", parked and self.authority("parked_preferences"),
                         "Runs once in Park before READY. StarPilot steering and speed control stay off for this startup.")
    rows.append(replace(row, available=row.available and self._readable("KonaRadarTesting"),
                        vehicle_fingerprint=wind_test[0], capability=wind_test))
  avh_capability = self._subaru_avh_capability()
  if avh_capability is not None:
    row = self._bool_row("SubaruAvhStartup", "AVH On at Startup", parked and self.authority("parked_preferences"),
                         "Requests AVH ON once in Park with the engine running after the next startup.")
    rows.append(replace(row, available=row.available and self._readable("SubaruAvhStartup"), capability=avh_capability))
  startup_capability = self._subaru_startup_capability()
  if startup_capability is not None:
    row = self._bool_row("SubaruStopStartOff", "Stop/Start Off at Startup", parked and self.authority("parked_preferences"),
                         "Requests Stop/Start OFF once while stationary in Park or Neutral after the next startup.")
    rows.append(replace(row, available=row.available and self._readable("SubaruStopStartOff"), capability=startup_capability))
  subaru_sng_capability = self._subaru_sng_capability()
  if subaru_sng_capability is not None:
    row = self._bool_row("SubaruSNG", "Stop-and-Go Assistance", parked and self.authority("parked_preferences"),
                         "Helps factory ACC hold at a standstill. Factory ACC handles resuming. Applies after the next startup.")
    rows.append(replace(row, available=row.available and self._readable("SubaruSNG"), capability=subaru_sng_capability))
  rows.extend(hyundai_software_cruise.rows(self, parked))
  rows.extend(stock_slc_settings.rows(self, parked))
  rows.extend(subaru_software_cruise.rows(self, parked))
  rows.extend(volvo_vehicle_settings.rows(self, parked))
  sng_capability = self._gm_stop_capability("VoltSNG")
  if sng_capability is not None:
    row = self._bool_row("VoltSNG", "Volt Stop-and-Go Assistance", parked and self.authority("parked_preferences"),
                         "Assists automatic resume from a cruise-controlled stop. Requires StarPilot speed control; applies after the next startup")
    rows.append(replace(row, available=row.available and self._readable("VoltSNG"), capability=sng_capability))
  one_pedal_capability = self._gm_stop_capability("VoltOnePedalMode")
  if one_pedal_capability is not None:
    row = self._bool_row("VoltOnePedalMode", "Volt One-Pedal Driving", parked and self.authority("parked_preferences"),
                         "With cruise main on and cruise disengaged, slows and holds when you lift off the accelerator in Low or single-pedal mode. " +
                         "Requires StarPilot speed control; applies after the next startup")
    rows.append(replace(row, available=row.available and self._readable("VoltOnePedalMode"), capability=one_pedal_capability))
  gm_hold_capability = self._gm_stop_capability("GMAutoHold")
  if gm_hold_capability is not None:
    from opendbc.car.gm.values import CAR
    release = "gas" if gm_hold_capability[0] == CAR.BUICK_LACROSSE else "gas or regen paddle"
    row = self._bool_row("GMAutoHold", "Automatic Brake Hold", parked and self.authority("parked_preferences"),
                         f"Holds the brakes at a stop with cruise main on. Press the {release} to release. " +
                         "Requires StarPilot speed control and applies after the next startup")
    rows.append(replace(row, available=row.available and self._readable("GMAutoHold"), capability=gm_hold_capability))
  pitch_capability = self._long_pitch_capability()
  if pitch_capability is not None:
    row = self._bool_row("LongPitch", "Grade Compensation", configurable and self.authority("preferences"),
                         "Compensates acceleration and braking for road grade. Refreshes during the drive.", level=SettingLevel.ADVANCED)
    rows.append(replace(row, available=row.available and self._readable("LongPitch"), capability=pitch_capability))
  cp = self.vehicle_params()
  policy = self.aol_settings_policy(cp)
  capability = self._capability("aol")
  if policy.paddle_pause:
    nostalgia, source, valid = self._value("NostalgiaMode")
    readable = self._readable("NostalgiaMode")
    nostalgia_allowed = configurable and self.authority("aol") and capability is not None and readable
    rows.append(FeatureRow("NostalgiaMode", "Left Paddle Longitudinal Pause",
                           "On" if nostalgia == "1" else "Off" if nostalgia == "0" else "Invalid saved value",
                           source, ("Off", "On") if valid and nostalgia in ("0", "1") else (),
                           available=nostalgia_allowed,
                           reason=("Pause acceleration and braking while Always On Lateral keeps steering"
                                   if valid and nostalgia in ("0", "1") else
                                   "Choose Off to repair the saved preference"),
                           capability=capability, repair_value="Off" if nostalgia not in ("0", "1") else ""))
  return rows
