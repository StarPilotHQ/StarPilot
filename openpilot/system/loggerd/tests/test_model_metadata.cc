#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>

#include "system/loggerd/logger.h"
#include "system/loggerd/settings_snapshot.h"
#include "system/loggerd/model_metadata.h"

namespace fs = std::filesystem;
using logger_model_metadata::collect;
using logger_model_metadata::Fields;

static void require(bool value, const char *message) {
  if (!value) { std::cerr << message << '\n'; std::exit(1); }
}

static void put(const fs::path &path, const std::string &data) {
  fs::create_directories(path.parent_path());
  std::ofstream stream(path, std::ios::binary);
  stream << data;
  require(stream.good(), "fixture write");
}

static std::string receipt(const std::string &id = "sc23", const std::string &variant = "small",
                           const std::string &reason = "null", const std::string &stamp = "100") {
  return "{\"version\":1,\"pid\":123,\"processStartTicks\":321,\"loadedMonoNs\":" + stamp +
         ",\"modelId\":\"" + id + "\",\"variant\":\"" + variant + "\",\"artifactSha256\":\"" +
         std::string(64, 'a') + "\",\"fallbackReason\":" + reason + "}";
}

int main() {
  const char *base = std::getenv("TMPDIR");
  const std::string pattern = std::string(base ? base : "/tmp") + "/starpilot-model-metadata-XXXXXX";
  std::vector<char> writable(pattern.begin(), pattern.end());
  writable.push_back(0);
  const char *temporary = mkdtemp(writable.data());
  require(temporary != nullptr, "private fixture directory");
  const fs::path root(temporary), catalog = root / "bundled.json", models = root / "models";
  const fs::path load = root / "shm/starpilot_modeld_test/load-v1.json", proc = root / "proc/123/stat";
  const std::string head = "{\"generation\":\"v26\",\"compiler_revision\":\"9d0446a4ba8a532c8b674fb6ad795af015cd9dcf\","
                           "\"artifact_abi\":\"tinygrad_single_v1_arena\",\"models\":[";
  put(catalog, head + "{\"id\":\"rdf43\",\"name\":\"RDF V4\",\"version\":\"v15\"},"
                     "{\"id\":\"sc23\",\"name\":\"Secret Good\",\"version\":\"v8\"},"
                     "{\"id\":\"cinquev3\",\"name\":\"Cinque\",\"version\":\"v8\",\"uses_external_gpu\":true}]}");
  const auto sample = [&](uint64_t now = 1000) { return collect(catalog, models, root / "shm", "test", root / "proc", now); };
  auto fields = sample();
  require(fields["requestedSmallId"] == "rdf43" && fields["requestedSmallName"] == "RDF V4", "startup saved default");
  require(fields["lastConfirmedLoadedId"] == "unavailable" && fields["receiptStatus"] == "unavailable at snapshot", "startup never selected-as-loaded");
  put(models / "preferences.json", "{\"small\":\"sc23\",\"big\":\"cinquev3\",\"randomizer\":true}");
  std::string stat = "123 (modeld with ) parentheses) S";
  for (int i = 0; i < 18; ++i) stat += " 0";
  put(proc, stat + " 321 0 0\n");
  put(load, receipt());
  chmod(load.parent_path().c_str(), 0700);
  fields = sample();
  require(fields["requestedSmallName"] == "Secret Good" && fields["requestedChestnutId"] == "cinquev3", "requested profiles distinct");
  require(fields["lastConfirmedLoadedId"] == "sc23" && fields["lastConfirmedLoadedName"] == "Secret Good" && fields["lastConfirmedLoadedVariant"] == "small", "exact live load");
  require(fields["currentIdentityStatus"].find("not established") != std::string::npos, "even a retained receipt is not current-identity proof");
  require(fields["clockDomain"] == "CLOCK_MONOTONIC" && fields["snapshotMonoTime"] == "1000", "explicit snapshot clock");
  put(load, receipt("rdf43", "small", "\"selected-load-failed\""));
  fields = sample();
  require(fields["lastConfirmedLoadedId"] == "rdf43" && fields["requestedSmallId"] == "sc23" && fields["lastConfirmedFallbackReason"] == "selected-load-failed", "fallback separate from request");
  put(load, receipt("rdf43", "small", "\"chestnut-run-stalled\""));
  require(sample()["lastConfirmedFallbackReason"] == "chestnut-run-stalled", "recovery reason retained");
  put(load, receipt("cinquev3", "chestnut"));
  require(sample()["lastConfirmedLoadedVariant"] == "chestnut", "runtime switch actual receipt");
  put(models / "preferences.json", "{\"small\":\"rdf43\",\"big\":\"\"}");
  fields = sample();
  require(fields["lastConfirmedLoadedId"] == "cinquev3" && fields["requestedSmallId"] == "rdf43", "next-start selection does not rewrite actual load");
  put(models / "preferences.json", "{\"small\":\"unknown-saved-model\",\"big\":\"\"}");
  fields = sample();
  require(fields["requestedSmallId"] == "unknown-saved-model" && fields["requestedSmallName"] == "unresolved", "unknown saved intent is not a fabricated RDF default");
  require(fields["lastConfirmedLoadedId"] == "cinquev3", "unresolved selection does not rewrite receipt identity");
  put(models / "preferences.json", "{\"small\":\"sc23\",\"big\":\"\"}");
  put(load, receipt());
  put(proc, stat + " 322\n");
  require(sample()["lastConfirmedLoadedId"] == "unavailable", "PID reuse/start ticks mismatch refused");
  put(proc, stat + " 321\n");
  require(sample(99)["lastConfirmedLoadedId"] == "unavailable", "future load clock refused");
  require(sample(10000000000000000000ULL)["lastConfirmedLoadedId"] == "sc23", "long lived load has no age TTL");
  put(load, receipt("sc23", "small", "null", "9007199254740993"));
  require(sample(9007199254740993ULL)["lastConfirmedLoadedMonoNs"] == "9007199254740993", "uint64 timestamp exact above double precision");
  put(load, receipt("sc23", "small", "null", "18446744073709551616"));
  require(sample()["lastConfirmedLoadedId"] == "unavailable", "uint64 overflow refused");
  put(load, receipt() + std::string(1025, ' '));
  require(sample()["lastConfirmedLoadedId"] == "unavailable", "oversize receipt refused");
  fs::remove(load);
  mkfifo(load.c_str(), 0600);
  require(sample()["lastConfirmedLoadedId"] == "unavailable", "FIFO does not block");
  fs::remove(load);
  put(root / "outside.json", receipt());
  fs::create_symlink(root / "outside.json", load);
  require(sample()["lastConfirmedLoadedId"] == "unavailable", "receipt symlink refused");
  fs::remove(load);
  put(load, receipt());
  auto duplicate = receipt();
  duplicate.insert(1, "\"pid\":456,");
  put(load, duplicate);
  require(sample()["lastConfirmedLoadedId"] == "unavailable", "duplicate receipt field refused");
  put(load, receipt());
  fs::remove(catalog);
  require(sample()["lastConfirmedLoadedName"] == "unresolved", "catalog failure never substitutes selected name");
  require(sample()["requestedSmallId"] == "sc23" && sample()["requestedSmallName"] == "unresolved", "catalog failure preserves raw requested ID");

  // Real Cap'n Proto serialization and zstd qlog opening bytes. The production
  // logger calls this same snapshot-copy function before writing each segment.
  MessageBuilder original;
  auto event = original.initEvent();
  event.setLogMonoTime(1234);
  auto init = event.initInitData();
  init.setWallTimeNanos(9876);
  init.setKernelVersion("Linux version 4.9.103 traceable-original");
  auto entries = init.initCommands().initEntries(2);
  entries[0].setKey("original");
  entries[0].setValue(capnp::Data::Reader(reinterpret_cast<const kj::byte *>("kept"), 4));
  entries[1].setKey("starpilot.model.lastConfirmedLoadedId");
  entries[1].setValue(capnp::Data::Reader(reinterpret_cast<const kj::byte *>("old"), 3));
  const auto words = capnp::messageToFlatArray(original);
  const auto prefs = root / "params";
  put(prefs / "GentleCurveSlowdown", "1");
  put(prefs / "LongitudinalPersonalityProfiles", R"({"enabled":false,"extraStoppedGapM":3.048,"unknown":"private"})");
  put(prefs / "StarPilotControllerBindings", R"({"bindings":[{"deviceId":"private","name":"private","slot":2,"code":4}]})");
  put(prefs / "VASMPreferences", R"({"enabled":true,"annotation":"private"})");
  put(prefs / "AccessToken", "private");
  put(prefs / "LaneChangePreferences", "{");
  put(prefs / "VehicleSelection", std::string(65537, ' '));
  const auto modules = root / "zerog";
  const std::string slot(64, 'a');
  const std::string manifest(64, 'b');
  auto snapshot = [&](const std::string &running = "") { return logger_zerog::snapshot(modules, running, false); };
  require(snapshot()["tuning"] == "noDrivingModule", "never installed");
  require(snapshot(slot)["tuning"] == "unknown", "unidentified running slot");
  const auto file = modules / "state.json";
  put(file, "{");
  require(snapshot()["tuning"] == "unknown", "malformed state must not establish stock");
  put(file, std::string(256 * 1024 + 1, ' '));
  require(snapshot()["tuning"] == "unknown", "state size limit");
  using json11::Json;
  Json::object theme{{"id", "theme"}, {"source", std::string(20, 'c')}, {"kind", "Theme"}, {"manifest", manifest},
                     {"version", "1.2.3"}, {"enabled", true}, {"url", "private"}, {"description", "private"},
                     {"settings", Json::array{Json::object{{"id", "visible"}, {"type", "toggle"}},
                                              Json::object{{"id", "style"}, {"type", "select"}, {"choices", Json::array{"Blue", "Gold"}}},
                                              Json::object{{"id", "count"}, {"type", "slider"}},
                                              Json::object{{"id", "invalid"}, {"type", "select"}, {"choices", Json::array{"Blue"}}}}},
                     {"settingValues", Json::object{{"visible", false}, {"style", "Gold"}, {"count", 5}, {"invalid", "private"}, {"token", "private"}}}};
  auto save_modules = [&](const Json::array &items) {
    put(file, Json(Json::object{{"installed", items}, {"sources", Json::array{}}, {"active", Json::object{}}}).dump());
  };
  save_modules({theme});
  const auto themed = snapshot();
  require(themed["tuning"] == "noDrivingModule" && themed.dump().find("private") == std::string::npos, "theme privacy");
  const auto values_saved = themed["modules"][0]["settings"];
  require(values_saved["visible"] == false && values_saved["count"] == 5 && values_saved["style"] == "Gold", "controls retained");
  Json::object port{{"id", "port"}, {"kind", "Port"}, {"source", std::string(20, 'd')}, {"version", "1.0.0"}, {"manifest", manifest},
                    {"slot", slot}, {"enabled", true}, {"port", Json::object{{"system", true}}},
                    {"files", Json::array{Json::object{{"path", "openpilot/helper.py"}}, Json::object{{"path", "openpilot/driver.py"}}}},
                    {"requires", Json::object{{"openpilot/driver.py", std::string(40, 'f')}}}};
  save_modules({theme, port});
  require(snapshot()["restartPending"] == true && snapshot()["tuning"] == "exclude", "pending port");
  const auto active = snapshot(slot);
  const auto paths = active["modules"][1]["pythonModules"];
  require(active["tuning"] == "exclude" && active["modules"][1]["running"] == true, "running slot");
  require(paths["openpilot.helper"] == "added" && paths["openpilot.driver"] == "modified", "process ownership");
  Json::array combined;
  for (int i = 0; i < 40; ++i) {
    auto member = port;
    member["id"] = "port" + std::to_string(i);
    combined.emplace_back(member);
  }
  save_modules(combined);
  const auto stack = snapshot(slot);
  require(stack["modules"].array_items().size() == 40 && stack["modules"][39]["running"] == true &&
          stack["tuning"] == "exclude" && stack["restartPending"] == false, "combined system modules share one running build");
  port["enabled"] = false;
  save_modules({port});
  require(snapshot(slot)["tuning"] == "exclude" && snapshot(slot)["restartPending"] == true, "running despite disable");
  require(snapshot()["tuning"] == "noDrivingModule", "disabled and unloaded");
  put(modules / "safe-mode", "");
  require(snapshot()["tuning"] == "unknown", "recovery is not a clean sample");
  fs::remove(file);
  fs::create_symlink(prefs / "AccessToken", file);
  require(snapshot().dump().find("private") == std::string::npos && snapshot()["tuning"] == "unknown", "no links");

  fs::remove(file);
  fs::remove(modules / "safe-mode");
  save_modules({theme});
  const auto settings = logger_settings::snapshot(prefs, modules);
  require(settings["zeroG"]["modules"][0]["settings"] == values_saved, "ZeroG in settings snapshot");
  require(settings["LongitudinalPersonalityProfiles"]["extraStoppedGapM"].number_value() == 3.048, "saved gap retained");
  require(settings["StarPilotControllerBindings"]["bindings"][0]["slot"] == 2, "controller slot retained");
  require(settings["VASMPreferences"]["enabled"] == true && settings.dump().find("private") == std::string::npos, "private fields excluded");
  require(settings["LaneChangePreferences"].is_null() && settings["VehicleSelection"].is_null(), "invalid settings omitted");
  put(prefs / "GentleCurveSlowdown", "0");
  require(settings["GentleCurveSlowdown"] == true && logger_settings::snapshot(prefs, modules)["GentleCurveSlowdown"] == false, "snapshot refreshed");
  auto updated = logger_model_init_data(words.asPtr(), sample(), settings.dump());
  for (const auto *name : {"qlog.zst", "rlog.zst"}) {
    ZstdFileWriter writer((root / name).string(), LOG_COMPRESSION_LEVEL);
    writer.write(updated.asBytes());
  }
  const auto qlog = zstd_decompress(util::read_file((root / "qlog.zst").string()));
  require(qlog == zstd_decompress(util::read_file((root / "rlog.zst").string())), "both logs retain identical opening metadata");
  AlignedBuffer aligned;
  capnp::FlatArrayMessageReader reader(aligned.align(qlog.data(), qlog.size()));
  const auto recorded = reader.getRoot<cereal::Event>();
  require(recorded.getLogMonoTime() == 1234 && recorded.getInitData().getWallTimeNanos() == 9876, "original route clocks preserved");
  require(recorded.getInitData().getKernelVersion() == "Linux version 4.9.103 traceable-original", "kernel log remains truthful");
  Fields values;
  for (auto entry : recorded.getInitData().getCommands().getEntries()) {
    const auto data = entry.getValue();
    values[entry.getKey().cStr()] = std::string(reinterpret_cast<const char *>(data.begin()), data.size());
  }
  require(values["starpilot.settings.v1"] == settings.dump(), "settings in both segment headers");
  require(values["original"] == "kept" && values["starpilot.model.lastConfirmedLoadedId"] == "sc23", "opening metadata refreshed without old identity");
  require(values["starpilot.model.clockDomain"] == "CLOCK_MONOTONIC", "clock domain serialized");
  fs::remove_all(root);
  return 0;
}
