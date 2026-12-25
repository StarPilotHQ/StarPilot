"""Volvo V40 parked preferences on the vehicle settings page: one registry for the rows, the apply dispatch and the
confirmation questions, so the shared StarPilot UI files only need one hook each (vehicle_feature_rows.vehicle_rows,
FeatureSettingsOwner._apply and vehicle_bool).

Handoff 0.61: the validated longitudinal / stop-and-go behaviour has no rows of its own any more; it is the Alpha Longitudinal
core (CarControllerParams.C1_ALPHA_LONG_CORE), explained by ALPHA_LONG_WARNING on the Alpha Longitudinal toggle. What is left
here is the standalone Auto Brake Hold."""

from openpilot.starpilot.car.volvo import auto_hold_settings

MODULES = (
  auto_hold_settings,
)
BY_KEY = {module.KEY: module for module in MODULES}
KEYS = frozenset(BY_KEY)

# What Alpha Longitudinal turns on for the V40 (C1_ALPHA_LONG_CORE + the param-114 safety mode chosen at car start)
ALPHA_LONG_WARNING = (
  "On the Volvo V40, Alpha Longitudinal also turns on openpilot braking behind a lead and for stop signs and red lights, " +
  "openpilot's own stop and hold at the line, and hands-off stop and go (it drives off again after your Resume or at a " +
  "green light). For openpilot's own stop below 25 km/h with no car ahead, the camera's automatic emergency braking is " +
  "OFF until ACC re-engages above about 33 km/h; City Safety stays on. Resume Assist presses Resume when the car queued " +
  "right in front of you pulls away, only with the camera locked on it, nothing stopping ahead and you watching the road. " +
  "Always be ready to brake.")

# (On question, Off question)
QUESTIONS = {
  auto_hold_settings.KEY: (
    "Turn on Volvo V40 Auto Brake Hold (alpha)? " + auto_hold_settings.DESCRIPTION + " Always be ready to brake.",
    "Turn off Auto Brake Hold? You press Set yourself at a stop again."),
}


def is_v40(fingerprint) -> bool:
  from opendbc.car.volvo.values import CAR
  return fingerprint is not None and str(fingerprint) == str(CAR.VOLVO_V40)


def rows(owner, parked: bool) -> list:
  out = []
  for module in MODULES:
    cap = module.capability(owner)
    if cap is not None:
      out.append(module.row(owner, parked, cap))
  return out


def apply(owner, request) -> bool:
  module = BY_KEY.get(request.key)
  return module is not None and module.apply(owner, request)


def confirmation_question(request) -> str:
  on, off = QUESTIONS[request.key]
  return on if request.value == "On" else off
