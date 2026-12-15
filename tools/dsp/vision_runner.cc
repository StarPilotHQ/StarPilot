// Persistent, DSP-only replay runner. stdin contains NHWC float32 inputs,
// or an RGB normalization table followed by uint8 BGR frames in --bgr-lut mode.
// stdout starts with tensor element counts, followed by float32 output frames.
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdlib>
#include <dlfcn.h>
#include <string>
#include <unistd.h>
#include <cmath>
#include <fstream>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <vector>

#include "DlContainer/IDlContainer.hpp"
#include "DlSystem/DlError.hpp"
#include "DlSystem/IUserBufferFactory.hpp"
#include "SNPE/SNPE.hpp"
#include "SNPE/SNPEBuilder.hpp"
#include "SNPE/SNPEFactory.hpp"

namespace ds = zdl::DlSystem;

struct Buffer {
  std::vector<float> data;
  std::unique_ptr<ds::IUserBuffer> handle;

  Buffer(zdl::SNPE::SNPE &net, const char *name, ds::UserBufferMap &map) {
    const auto attributes = net.getInputOutputBufferAttributes(name);
    if (!attributes) throw std::runtime_error(name);
    const auto dims = (*attributes)->getDims();
    std::vector<size_t> strides(dims.rank());
    size_t elements = 1;
    for (size_t i = dims.rank(); i > 0; --i) {
      if (!dims[i - 1] || elements > (8U << 20) / dims[i - 1]) throw std::runtime_error("invalid tensor dimensions");
      strides[i - 1] = elements * sizeof(float);
      elements *= dims[i - 1];
    }
    data.resize(elements);
    ds::UserBufferEncodingFloat encoding;
    handle = zdl::SNPE::SNPEFactory::getUserBufferFactory().createUserBuffer(data.data(), elements * sizeof(float), strides, &encoding);
    if (!handle) throw std::runtime_error(name);
    map.add(name, handle.get());
  }
};

int main(int argc, char **argv) try {
  if (argc == 2 && std::string(argv[1]) == "--listener") {
    void *library = dlopen("libcdsp_default_listener.so", RTLD_NOW);
    if (!library) throw std::runtime_error(dlerror());
    auto listen = reinterpret_cast<int (*)(int, char **)>(dlsym(library, "adsp_default_listener_start"));
    if (!listen) throw std::runtime_error(dlerror());
    return listen(0, nullptr);
  }
  if (argc < 3) throw std::runtime_error("usage: vision_runner model.dlc output_tensor [output_tensor ...]");
  auto offroad = [] { return std::ifstream("/data/params/d/IsOffroad").get() == '1'; };
  const bool shadow = argc == 4 && std::string(argv[1]) == "--vasm-shadow" && std::string(argv[3]) == "output0";
  const bool driving = argc >= 4 && std::string(argv[1]) == "--driving";
  if (shadow || driving) {
    --argc;
    ++argv;
  }
  const bool bgr_input = argc >= 4 && std::string(argv[1]) == "--bgr-lut";
  if (bgr_input) {
    --argc;
    ++argv;
  }
  if (!shadow && !driving && !offroad()) throw std::runtime_error("offroad replay only");
  std::ios::sync_with_stdio(false);
  auto runtime = ds::Runtime_t::DSP;
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
  while (!zdl::SNPE::SNPEFactory::isRuntimeAvailable(runtime)) {
    if ((!driving && !shadow) || std::chrono::steady_clock::now() >= deadline)
      throw std::runtime_error("DSP unavailable");
    usleep(50000);
  }
  auto model = zdl::DlContainer::IDlContainer::open(argv[1]);
  if (!model) throw std::runtime_error("could not open DLC");
  ds::StringList requested;
  for (int i = 2; i < argc; ++i) requested.append(argv[i]);
  auto net = zdl::SNPE::SNPEBuilder(model.get()).setRuntimeProcessor(runtime).setCPUFallbackMode(false)
    .setUseUserSuppliedBuffers(true).setOutputTensors(requested).build();
  if (!net) throw std::runtime_error(ds::getLastErrorString());
  auto names = net->getInputTensorNames();
  if (!names || (*names).size() != 1) throw std::runtime_error("expected one image input");
  ds::UserBufferMap inputs, outputs;
  Buffer input(*net, (*names).at(0), inputs);
  std::array<std::array<float, 3>, 256> normalize{};
  std::vector<unsigned char> bgr;
  if (bgr_input) {
    if (input.data.size() != 256 * 416 * 3 ||
        !std::cin.read(reinterpret_cast<char *>(normalize.data()), sizeof(normalize)) ||
        !std::all_of(normalize.begin(), normalize.end(), [](const auto &pixel) {
          return std::all_of(pixel.begin(), pixel.end(), [](float value) { return std::isfinite(value); });
        })) {
      throw std::runtime_error("invalid BGR input configuration");
    }
    bgr.resize(input.data.size());
  }
  std::vector<Buffer> result;
  result.reserve(argc - 2);
  for (int i = 2; i < argc; ++i) result.emplace_back(*net, argv[i], outputs);
  std::cout << input.data.size();
  for (const auto &r : result) std::cout << ' ' << r.data.size();
  std::cout << std::endl;
  auto *frame = bgr_input ? reinterpret_cast<char *>(bgr.data()) : reinterpret_cast<char *>(input.data.data());
  const size_t frame_bytes = bgr_input ? bgr.size() : input.data.size() * sizeof(float);
  while (std::cin.read(frame, frame_bytes)) {
    if (!shadow && !driving && !offroad()) throw std::runtime_error("device went onroad");
    if (bgr_input) {
      for (size_t i = 0; i < bgr.size(); i += 3) {
        input.data[i] = normalize[bgr[i + 2]][0];
        input.data[i + 1] = normalize[bgr[i + 1]][1];
        input.data[i + 2] = normalize[bgr[i]][2];
      }
    }
    if (!net->execute(inputs, outputs)) throw std::runtime_error(ds::getLastErrorString());
    for (const auto &r : result) {
      if (r.handle->getOutputSize() != r.data.size() * sizeof(float) ||
          !std::all_of(r.data.begin(), r.data.end(), [](float x) { return std::isfinite(x); })) {
        throw std::runtime_error("invalid DSP output");
      }
      std::cout.write(reinterpret_cast<const char *>(r.data.data()), r.data.size() * sizeof(float));
    }
    std::cout.flush();
    if (!std::cout) return 1;
  }
  return std::cin.eof() && std::cin.gcount() == 0 ? 0 : 1;
} catch (const std::exception &e) {
  std::cerr << e.what() << '\n';
  return 1;
}
