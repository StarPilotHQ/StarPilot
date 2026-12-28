#pragma once

#include <cmath>
#include <initializer_list>
#include "system/loggerd/model_metadata.h"
#include "system/loggerd/zerog_snapshot.h"

// Saved preferences only. Never copy a full Params document or use this for replay control.
namespace logger_settings {
using json11::Json;
using logger_model_metadata::read_bounded;

inline bool identifier(const std::string &s) {
  return !s.empty() && s.size() <= 128 && s.find_first_not_of(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-") == std::string::npos;
}

inline Json::object fields(const Json &doc, std::initializer_list<const char *> names) {
  Json::object out;
  for (auto name : names) {
    const auto &value = doc[name];
    if (value.is_bool() || (value.is_number() && std::isfinite(value.number_value()))) out[name] = value;
  }
  return out;
}

inline void numbers(Json::object &out, const Json &doc, const char *key) {
  const auto &values = doc[key].array_items();
  if (doc[key].is_array() && values.size() <= 32 && std::all_of(values.begin(), values.end(), [](const Json &v) {
        return v.is_number() && std::isfinite(v.number_value());
      })) out[key] = doc[key];
}

inline Json profiles(const Json &doc) {
  auto out = fields(doc, {"schemaVersion", "enabled", "extraStoppedGapM"});
  for (auto key : {"selectedAccelerationProfile", "selectedDecelerationProfile"}) {
    if (identifier(doc[key].string_value())) out[key] = doc[key];
  }
  Json::object profiles;
  for (auto name : {"traffic", "aggressive", "standard", "relaxed"}) {
    Json::object categories;
    for (auto category : {"acceleration", "braking", "following"}) {
      const auto &config = doc["profiles"][name][category];
      if (!identifier(config["preset"].string_value())) continue;
      auto values = fields(config, {"legacyActivation"});
      values["preset"] = config["preset"];
      numbers(values, config, "curve");
      categories[category] = values;
    }
    if (!categories.empty()) profiles[name] = categories;
  }
  if (!profiles.empty()) out["profiles"] = profiles;
  return out;
}

inline Json vehicles(const Json &doc, bool torque) {
  Json::object out;
  for (const auto &[platform, config] : doc["vehicles"].object_items()) {
    if (!identifier(platform)) continue;
    auto choice = fields(config, {"forceTorque"});
    if (torque) {
      for (auto key : {"factor", "friction", "proportionalGain"}) {
        const auto &setting = config[key];
        if (setting["mode"] != "source" && setting["mode"] != "custom") continue;
        auto value = fields(setting, {"customValue"});
        value["mode"] = setting["mode"];
        choice[key] = value;
      }
    } else if (config["mode"] == "standard" || config["mode"] == "starpilot") {
      choice["mode"] = config["mode"];
    }
    if (!choice.empty()) out[platform] = choice;
  }
  return out;
}

inline Json controls(const Json &doc) {
  auto out = fields(doc, {"enabled"});
  Json::array slots;
  for (const auto &key : doc["slots"].array_items()) {
    slots.push_back(identifier(key.string_value()) ? key : Json());
  }
  if (!slots.empty()) out["slots"] = slots;
  Json::array buttons;
  for (const auto &binding : doc["bindings"].array_items()) {
    buttons.emplace_back(fields(binding, {"code", "slot"}));  // Exclude device IDs and names.
  }
  if (!buttons.empty()) out["bindings"] = buttons;
  Json::object wheel;
  for (const auto &[key, binding] : doc["bindings"].object_items()) {
    if (!identifier(key) || !identifier(binding["key"].string_value())) continue;
    auto action = fields(binding, {"value"});
    action["key"] = binding["key"];
    wheel[key] = action;
  }
  if (!wheel.empty()) out["bindings"] = wheel;
  return out;
}

inline Json snapshot(const std::string &root, const std::string &zerog_root = "/data/starpilot/zerog") {
  Json::object saved;
  const char *slot = std::getenv("STARPILOT_ZEROG_SLOT");
  saved["zeroG"] = logger_zerog::snapshot(zerog_root, slot ? slot : "", std::getenv("STARPILOT_ZEROG_FIRMWARE") != nullptr);
  for (auto key : {"CurveSpeedController", "CurveSpeedControllerNoLead", "GentleCurveSlowdown",
                   "ShowCSCStatus", "StarPortEnabled", "MapdShadowEnabled"}) {
    const auto raw = read_bounded(root + "/" + key, 1);
    if (raw == "0" || raw == "1") saved[key] = raw == "1";
  }
  for (const std::string key : {"LongitudinalPersonalityProfiles", "LaneChangePreferences", "ConditionalModeConfig",
                                "SLCOffsetSchedule", "LateralControllerSelection", "TorqueOverrideDocument",
                                "StarPilotControllerBindings", "CarControlAssignments", "VASMPreferences",
                                "OffroadPowerPreferences", "SentryMotionPreferences", "VehicleSelection", "OnroadCustomizations"}) {
    const auto doc = logger_model_metadata::document(read_bounded(root + "/" + key, 65536));
    if (!doc.is_object()) continue;
    if (key == "LongitudinalPersonalityProfiles") saved[key] = profiles(doc);
    if (key == "LaneChangePreferences") saved[key] = fields(doc, {"enabled", "minimumSpeedMps", "onePerSignal",
        "autoLaneChange", "autoDelayS", "minimumLaneWidthM", "closeGap", "closeGapSeconds", "durationS",
        "turnSignalGuidance", "autoRequiresCruise"});
    if (key == "ConditionalModeConfig") saved[key] = fields(doc["cem"], {"stop_lights", "model_stop_s"});
    if (key == "SLCOffsetSchedule") {
      Json::object schedule;
      numbers(schedule, doc, "bounds_mps");
      numbers(schedule, doc, "offsets_mps");
      saved[key] = schedule;
    }
    if (key == "LateralControllerSelection" || key == "TorqueOverrideDocument") saved[key] = vehicles(doc, key == "TorqueOverrideDocument");
    if (key == "StarPilotControllerBindings" || key == "CarControlAssignments") saved[key] = controls(doc);
    if (key == "VASMPreferences") saved[key] = fields(doc, {"enabled", "confidence", "smoothSeconds"});
    if (key == "OffroadPowerPreferences") saved[key] = fields(doc, {"enabled", "delayHours", "cutoffTenths"});
    if (key == "SentryMotionPreferences") saved[key] = fields(doc, {"enabled", "sensitivity", "warningTimeSeconds"});
    if (key == "VehicleSelection" && identifier(doc["platform"].string_value())) saved[key] = doc["platform"];
    if (key == "OnroadCustomizations") saved[key] = fields(doc, {"clock24Hour", "reduceMotion"});
  }
  return saved;
}
}  // namespace logger_settings
