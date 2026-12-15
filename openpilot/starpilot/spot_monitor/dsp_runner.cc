// Persistent, DSP-only replay runner. stdin starts with the 256 x 3 float32
// normalization table (uint8 value, then RGB channel), then holds consecutive
// NHWC uint8 RGB inputs, each expanded through that table into the model's
// float32 input. stdout starts with one line of element counts (input, then
// outputs in argument order) and "u8", followed by float32 output frames.
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <dlfcn.h>
#include <string>
#include <unistd.h>
#include <signal.h>
#include <sys/prctl.h>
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
  const auto parent = getppid();
  if (prctl(PR_SET_PDEATHSIG, SIGTERM) || parent == 1 || getppid() != parent) return 1;
  if (argc == 2 && std::string(argv[1]) == "--listener") {
    void *library = dlopen("libcdsp_default_listener.so", RTLD_NOW);
    if (!library) throw std::runtime_error(dlerror());
    auto listen = reinterpret_cast<int (*)(int, char **)>(dlsym(library, "adsp_default_listener_start"));
    if (!listen) throw std::runtime_error(dlerror());
    return listen(0, nullptr);
  }
  if (argc != 2) throw std::runtime_error("usage: dsp_runner model.dlc");
  std::ios::sync_with_stdio(false);
  std::vector<float> table(256 * 3);
  if (!std::cin.read(reinterpret_cast<char *>(table.data()), table.size() * sizeof(float)) ||
      !std::all_of(table.begin(), table.end(), [](float x) { return std::isfinite(x); }))
    throw std::runtime_error("invalid normalization table");
  auto runtime = ds::Runtime_t::DSP;
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
  while (!zdl::SNPE::SNPEFactory::isRuntimeAvailable(runtime)) {
    if (std::chrono::steady_clock::now() >= deadline) throw std::runtime_error("DSP unavailable");
    usleep(50000);
  }
  // SNPE pathname loading does not support sealed memfd paths. Use its
  // buffer API so the exact verified bytes remain immutable after loading.
  std::ifstream source(argv[1], std::ios::binary);
  std::vector<uint8_t> model_bytes(3113721);
  source.read(reinterpret_cast<char *>(model_bytes.data()), model_bytes.size());
  if (source.gcount() != static_cast<std::streamsize>(model_bytes.size()) || source.peek() != EOF)
    throw std::runtime_error("invalid VASM model bytes");
  auto model = zdl::DlContainer::IDlContainer::open(model_bytes);
  if (!model) throw std::runtime_error("could not open DLC");
  ds::StringList requested;
  requested.append("logits");
  auto net = zdl::SNPE::SNPEBuilder(model.get()).setRuntimeProcessor(runtime).setCPUFallbackMode(false)
    .setUseUserSuppliedBuffers(true).setOutputTensors(requested).build();
  if (!net) throw std::runtime_error(ds::getLastErrorString());
  auto names = net->getInputTensorNames();
  if (!names || (*names).size() != 1) throw std::runtime_error("expected one image input");
  ds::UserBufferMap inputs, outputs;
  Buffer input(*net, (*names).at(0), inputs);
  std::vector<Buffer> result;
  result.emplace_back(*net, "logits", outputs);
  if (input.data.size() != 2 * 128 * 192 * 3 || result[0].data.size() != 4)
    throw std::runtime_error("unexpected VASM batch-2 tensor dimensions");
  std::cout << input.data.size();
  for (const auto &r : result) std::cout << ' ' << r.data.size();
  std::cout << " u8" << std::endl;
  std::vector<uint8_t> pixels(input.data.size());
  while (std::cin.read(reinterpret_cast<char *>(pixels.data()), pixels.size())) {
    float *data = input.data.data();
    for (size_t i = 0; i < pixels.size(); i += 3) {
      data[i] = table[pixels[i] * 3];
      data[i + 1] = table[pixels[i + 1] * 3 + 1];
      data[i + 2] = table[pixels[i + 2] * 3 + 2];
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
