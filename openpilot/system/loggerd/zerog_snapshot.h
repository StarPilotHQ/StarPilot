#pragma once

#include <cmath>
#include <cstdlib>
#include "system/loggerd/model_metadata.h"

namespace logger_zerog {
using json11::Json;

inline bool hex_id(const std::string &value, size_t length) {
  return value.size() == length && value.find_first_not_of("0123456789abcdef") == std::string::npos;
}

inline bool token(const std::string &value, size_t limit) {
  return !value.empty() && value.size() <= limit && value.find_first_not_of(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-") == std::string::npos;
}

// Only declared switches, bounded sliders and exact menu choices. Never copy a
// manifest, arbitrary saved strings, source URLs, startup tokens or error text.
inline Json preferences(const Json &item) {
  Json::object saved;
  for (const auto &setting : item["settings"].array_items()) {
    const auto &key = setting["id"].string_value();
    if (!token(key, 48) || saved.size() >= 24) continue;
    const auto &value = item["settingValues"][key];
    const auto &choices = setting["choices"].array_items();
    if ((setting["type"] == "toggle" && value.is_bool()) ||
        (setting["type"] == "slider" && value.is_number() && std::abs(value.number_value()) <= 1000000 &&
         std::floor(value.number_value()) == value.number_value()) ||
        (setting["type"] == "select" && value.is_string() && value.string_value().size() <= 256 &&
         std::find(choices.begin(), choices.end(), value) != choices.end())) saved[key] = value;
  }
  const auto &values = item["settingValues"];
  if (item["assets"]["sticker.png"].is_string() && values["showSticker"].is_bool()) saved["showSticker"] = values["showSticker"];
  if (item["starboard"]["styles"].is_array()) {
    for (auto key : {"sbStyle", "sbPanels", "sbRoad", "sbWidgets", "sbGalaxy"}) {
      const auto &value = values[key];
      if (!value.is_string() || value.string_value().size() > 128) continue;
      const auto &styles = item["starboard"]["styles"].array_items();
      if (value == "Match style" || value == "Leave unchanged" ||
          std::any_of(styles.begin(), styles.end(), [&](const Json &s) { return s["name"] == value; })) saved[key] = value;
    }
    const auto &priority = values["sbPriority"];
    if (priority.is_number() && priority.number_value() >= 0 && priority.number_value() <= 10) saved["sbPriority"] = priority;
  }
  return saved;
}

// A system package can add a Python process or change an existing one. Only
// new entry points matched to an observed process can own its CPU samples.
inline Json python_modules(const Json &item) {
  Json::object modules;
  for (const auto &file : item["files"].array_items()) {
    auto path = file["path"].string_value();
    if (path.size() > 240 || path.rfind("openpilot/", 0) != 0 || path.compare(path.size() - 3, 3, ".py") != 0) continue;
    const bool added = item["requires"][path].is_null();
    path.resize(path.size() - 3);
    std::replace(path.begin(), path.end(), '/', '.');
    if (token(path, 240)) modules[path] = added ? "added" : "modified";
  }
  return modules;
}

inline Json snapshot(const std::string &root, const std::string &slot, bool firmware) {
  struct stat info{};
  const bool safe = lstat((root + "/safe-mode").c_str(), &info) == 0;
  Json::object result{{"schema", 1}, {"safeMode", safe}, {"firmwareRequested", firmware}, {"tuning", "unknown"}};
  if (hex_id(slot, 64)) result["runningSlot"] = slot;
  const auto path = root + "/state.json";
  if (lstat(root.c_str(), &info) == 0 && !S_ISDIR(info.st_mode)) return result;
  if (lstat(path.c_str(), &info) != 0) {
    if (errno == ENOENT && slot.empty() && !firmware && !safe) {
      result["tuning"] = "noDrivingModule";
      result["modules"] = Json::array{};
    }
    return result;
  }

  const auto state = logger_model_metadata::document(logger_model_metadata::read_bounded(path, 256 * 1024));
  const auto &installed = state["installed"];
  if (!installed.is_array() || installed.array_items().size() > 32 || !state["active"].is_object() ||
      !state["sources"].is_array() || (!state["native"].is_null() && !state["native"].is_object())) return result;
  const auto &native = state["native"];
  const auto &good = native["good"]["slot"].string_value();
  const auto &trial = native["trial"].string_value();
  if (hex_id(good, 64)) result["confirmedSlot"] = good;
  if (hex_id(trial, 64)) result["trialSlot"] = trial;
  bool exclude = !slot.empty() || firmware || !trial.empty() || !good.empty() || !state["active"]["vehicle.json"].is_null();
  bool unknown = safe;
  std::string selected;
  Json::array modules;
  for (const auto &item : installed.array_items()) {
    const auto &kind = item["kind"].string_value();
    const auto &id = item["id"].string_value();
    if (!token(id, 80) || !token(item["version"].string_value(), 48) || !hex_id(item["source"].string_value(), 20) ||
        !item["enabled"].is_bool() || (kind != "Source" && kind != "Theme" && kind != "Sound" && kind != "Bundle" &&
        kind != "Port" && kind != "Vehicle" && kind != "Models")) return result;
    const auto &saved_slot = item["slot"].string_value();
    const bool running = !slot.empty() && slot == saved_slot;
    const bool enabled = item["enabled"].bool_value();
    const bool driving = kind == "Port" || kind == "Vehicle" || kind == "Models" || !saved_slot.empty() || item["port"].is_object();
    Json::object row{{"id", id}, {"source", item["source"]}, {"version", item["version"]}, {"kind", kind},
                     {"enabled", enabled}, {"drivingCode", driving}, {"settings", preferences(item)}};
    for (auto key : {"commit", "base", "manifest", "slot", "tree"}) {
      const auto &value = item[key].string_value();
      if (hex_id(value, 40) || hex_id(value, 64)) row[key] = value;
    }
    if (item["experimental"].bool_value()) row["experimental"] = true;
    if (item["channel"] == "beta") row["beta"] = true;
    if (item["requiredProvider"] == "konik") row["requiresKonik"] = true;
    if (kind == "Port") {
      if (enabled) selected = saved_slot;
      row["running"] = running;
      row["system"] = item["port"]["system"].bool_value();
      row["customFirmware"] = !item["port"]["firmware"].object_items().empty();
      if (item["port"]["dashcam"].is_bool()) row["dashcam"] = item["port"]["dashcam"];
      if (running && item["port"]["system"].bool_value()) row["pythonModules"] = python_modules(item);
    }
    if (enabled && driving) exclude = true;
    if (enabled && kind != "Source" && !hex_id(item["manifest"].string_value(), 64)) unknown = true;
    modules.emplace_back(row);
  }
  result["modules"] = modules;
  result["restartPending"] = selected != slot;
  result["tuning"] = exclude ? "exclude" : (unknown ? "unknown" : "noDrivingModule");
  return result;
}
}  // namespace logger_zerog
