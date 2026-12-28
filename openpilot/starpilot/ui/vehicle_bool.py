"""Confirmation text for parked vehicle preferences."""

from openpilot.starpilot.car.hyundai.settings import AEB_ICON_KEYS
from openpilot.starpilot.car.volkswagen.preferences import MUTE_CLUSTER_TAKEOVER
from openpilot.starpilot.car.volvo import vehicle_settings as volvo_vehicle_settings

VEHICLE_BOOL_KEYS = frozenset((*AEB_ICON_KEYS.values(),
                              MUTE_CLUSTER_TAKEOVER, "KonaRadarTesting", "AlphaLongitudinalEnabled", "SubaruAvhStartup", "SubaruStopStartOff", "SubaruSNG",
                              "SubaruRedneckCruise", "RedneckCruise", "SLCCruiseAdjustments", "ToyotaFarRadarLead", "EarlyRadarLead",
                              "ToyotaEnhancedBsm", "ToyotaDashDistanceSync",
                              "NavHeadDisplay", "NavModelInputs", "NavModelTurnCommand", "NavAutoDrive",
                              "GMPedalLongitudinal", "DisableOpenpilotLongitudinal", "LongPitch", "VoltSNG", "SNGHack", "GMAutoHold", "VoltOnePedalMode",
                              "TeslaCoopSteering", "TeslaAOLDisengageOnBrake", "TeslaSpeedSync", "TeslaParkOffroad",
                              "RemoteStartBootsComma", "HKGRemoteStartBootsComma", "IgnoreIgnitionLine", "TeslaWakeOnCAN")) | volvo_vehicle_settings.KEYS


def confirmation_question(request):
  if request.value not in ("On", "Off"):
    raise ValueError("Unsupported vehicle preference value")
  verb = "Enable" if request.value == "On" else "Disable"
  from openpilot.starpilot.ui.panda_wake_feature import LABELS
  if request.key in LABELS:
    return f"{verb} {LABELS[request.key][0].lower()}? This changes Panda firmware after the next device restart."
  if request.key in AEB_ICON_KEYS.values():
    return ("I understand that hiding the icon does not restore automatic emergency braking (AEB). " +
            "AEB remains disabled with Alpha Long. Hide the icon after restart?" if request.value == "On" else
            "Show the AEB off icon after restart?")
  if request.key in volvo_vehicle_settings.KEYS:
    return volvo_vehicle_settings.confirmation_question(request)
  if request.key == "KonaRadarTesting":
    if request.vehicle_fingerprint == "KIA_EV6_2025":
      return f"{verb} the parked Alpha Long startup test? Keep the car in Park and out of READY until the test finishes."
    return f"{verb} Radar Testing after restart? StarPilot steering and speed control will be off for the entire drive."
  if request.key == "AlphaLongitudinalEnabled":
    question = (f"{verb} Alpha Longitudinal after the next startup? StarPilot will request speed control instead of factory ACC. " +
                "Automatic Emergency Braking may be disabled; exact startup checks still apply.")
    if request.value == "On" and volvo_vehicle_settings.is_v40(getattr(request, "vehicle_fingerprint", None)):
      question += " " + volvo_vehicle_settings.ALPHA_LONG_WARNING
    return question
  if request.key == MUTE_CLUSTER_TAKEOVER:
    return ("Mute the cluster takeover chime and message after the next startup?" if request.value == "On" else
            "Restore the cluster takeover chime and message after the next startup?")
  if request.key == "GMPedalLongitudinal":
    return (f"{verb} Pedal Speed Control after the next startup? " +
            "A compatible connected interceptor must be detected before StarPilot can control it.")
  if request.key == "DisableOpenpilotLongitudinal":
    verb = "Turn off" if request.value == "On" else "Turn on"
    return f"{verb} StarPilot speed control after the next startup? Steering stays unchanged."
  if request.key == "SubaruAvhStartup":
    return f"{verb} AVH ON at the next startup? A bounded request runs once in Park with the engine running."
  if request.key == "SubaruStopStartOff":
    return f"{verb} Stop/Start OFF at the next startup? A bounded request runs once while stationary in Park or Neutral."
  if request.key == "SubaruSNG":
    return f"{verb} Subaru stop-and-go assistance after the next startup? Factory ACC retains speed control."
  if request.key == "SLCCruiseAdjustments":
    return f"{verb} SLC Cruise Adjustments after the next startup? Factory ACC keeps control of the pedals."
  if request.key == "RedneckCruise":
    return f"{verb} Redneck Cruise after the next startup? Factory cruise keeps control of the pedals."
  if request.key == "SubaruRedneckCruise":
    return f"{verb} software cruise after the next startup? Stock ACC keeps pedal control."
  if request.key == "ToyotaDashDistanceSync":
    return f"{verb} matching StarPilot personality to the Toyota dash distance after the next startup?"
  if request.key == "NavHeadDisplay":
    return f"{verb} the cyan navigation path next drive? Steering and speed control stay unchanged."
  if request.key == "NavModelTurnCommand":
    return f"{verb} telling navigation driving models the next turn and its distance next drive? They slow more for turns with it."
  if request.key == "NavAutoDrive":
    return f"{verb} Nav Auto Drive next drive? With a route set, StarPilot steers through its turns, forks and exits."
  if request.key == "NavModelInputs":
    return f"{verb} Experimental Navigation? Navigation driving models get your route and next turn next drive. Other models are unchanged."
  if request.key in ("ToyotaFarRadarLead", "EarlyRadarLead"):
    return f"{verb} early radar detection after the next startup? Incorrect detections may cause unexpected braking."
  if request.key == "ToyotaEnhancedBsm":
    return f"{verb} Enhanced Blind Spot Monitoring after the next startup?"
  if request.key == "SNGHack":
    return f"{verb} Toyota stop-and-go assistance after the next startup?"
  if request.key == "VoltSNG":
    return f"{verb} Volt stop-and-go assistance after the next startup?"
  if request.key == "GMAutoHold":
    from opendbc.car.gm.values import CAR
    release = "gas" if request.vehicle_fingerprint == CAR.BUICK_LACROSSE else "gas or regen paddle"
    return f"{verb} Automatic Brake Hold after the next startup? Press the {release} to release a hold."
  if request.key == "VoltOnePedalMode":
    return f"{verb} Volt one-pedal driving after the next startup? Lifting off the accelerator can apply the brakes with cruise disengaged and cruise main on."
  if request.key == "LongPitch":
    return f"{verb} compensation for road grade? This refreshes during the drive."
  if request.key == "TeslaCoopSteering":
    return f"{verb} Tesla cooperative steering after the next startup? Light steering input adjusts the assisted steering angle within its limits."
  if request.key == "TeslaAOLDisengageOnBrake":
    return f"{verb} disarming Always On Lateral with the brake after the next startup? This applies with either Tesla harness."
  if request.key == "TeslaParkOffroad":
    return f"{verb} Go Offroad in Park?"
  if request.key == "TeslaSpeedSync":
    return (f"{verb} Comma can set speed on Tesla dashboard? While it is on, StarPilot keeps its own set speed and scrolls the " +
            "Tesla's set speed to match it.")
  raise ValueError("Unsupported vehicle preference")
