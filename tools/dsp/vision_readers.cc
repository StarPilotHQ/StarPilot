// Persistent, DSP-only replay runner. stdin contains consecutive NHWC float32
// inputs. stdout starts with one line of element counts (input, then outputs
// in argument order), followed by the corresponding float32 output frames.
#include <algorithm>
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

struct DigitNetwork {
  std::unique_ptr<zdl::DlContainer::IDlContainer> model;
  std::unique_ptr<zdl::SNPE::SNPE> network;
  ds::UserBufferMap inputs, outputs;
  std::unique_ptr<Buffer> image, digits, advisory;

  explicit DigitNetwork(const char *path) : model(zdl::DlContainer::IDlContainer::open(path)) {
    if (!model) throw std::runtime_error("could not open digit model");
    ds::StringList requested;
    requested.append("digit_scores");
    requested.append("advisory");
    network = zdl::SNPE::SNPEBuilder(model.get()).setRuntimeProcessor(ds::Runtime_t::DSP)
      .setCPUFallbackMode(false).setUseUserSuppliedBuffers(true).setOutputTensors(requested).build();
    if (!network) throw std::runtime_error(ds::getLastErrorString());
    auto names = network->getInputTensorNames();
    if (!names || (*names).size() != 1) throw std::runtime_error("expected one digit crop");
    image = std::make_unique<Buffer>(*network, (*names).at(0), inputs);
    digits = std::make_unique<Buffer>(*network, "digit_scores", outputs);
    advisory = std::make_unique<Buffer>(*network, "advisory", outputs);
    if (image->data.size() != 3 * 128 * 128 || digits->data.size() != 19 || advisory->data.size() != 1)
      throw std::runtime_error("invalid digit model tensor dimensions");
  }

  void execute() {
    if (!network->execute(inputs, outputs)) throw std::runtime_error(ds::getLastErrorString());
    for (const auto *result : {digits.get(), advisory.get()}) {
      const size_t bytes = result->data.size() * sizeof(float);
      if (result->handle->getOutputSize() != bytes ||
          !std::all_of(result->data.begin(), result->data.end(), [](float x) { return std::isfinite(x); }))
        throw std::runtime_error("invalid DSP digit output");
      std::cout.write(reinterpret_cast<const char *>(result->data.data()), bytes);
    }
    std::cout.flush();
  }
};

int main(int argc, char **argv) try {
  const bool driving = argc > 1 && std::string(argv[1]) == "--driving";
  if (driving) {
    --argc;
    ++argv;
  }
  if (argc < 4 || argc > 5) throw std::runtime_error("expected three or four digit model paths");
  auto offroad = [] { return std::ifstream("/data/params/d/IsOffroad").get() == '1'; };
  if (!driving && !offroad()) throw std::runtime_error("offroad replay only");
  std::ios::sync_with_stdio(false);
  if (!zdl::SNPE::SNPEFactory::isRuntimeAvailable(ds::Runtime_t::DSP))
    throw std::runtime_error("DSP unavailable for digit readers");
  std::vector<std::unique_ptr<DigitNetwork>> readers;
  for (int i = 1; i < argc; ++i) readers.emplace_back(std::make_unique<DigitNetwork>(argv[i]));
  std::cout << "49152 19 1" << std::endl;
  char index;
  while (std::cin.get(index)) {
    if (!driving && !offroad()) throw std::runtime_error("device went onroad");
    auto &reader = *readers.at(static_cast<unsigned char>(index));
    auto &input = reader.image->data;
    if (!std::cin.read(reinterpret_cast<char *>(input.data()), input.size() * sizeof(float)))
      throw std::runtime_error("incomplete digit crop");
    reader.execute();
    if (!std::cout) return 1;
  }
  return std::cin.eof() && std::cin.gcount() == 0 ? 0 : 1;
} catch (const std::exception &error) {
  std::cerr << error.what() << '\n';
  return 1;
}
