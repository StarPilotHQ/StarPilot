// Offroad smoke test for the historical quantized driver-monitoring DLC.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iostream>
#include <vector>

#include "DlContainer/IDlContainer.hpp"
#include "DlSystem/DlError.hpp"
#include "DlSystem/ITensorFactory.hpp"
#include "SNPE/SNPE.hpp"
#include "SNPE/SNPEBuilder.hpp"
#include "SNPE/SNPEFactory.hpp"

int main(int argc, char **argv) {
  if (argc != 3) {
    std::cerr << "usage: probe model.dlc saved-1440x960-luma.raw\n";
    return 2;
  }
  char offroad = 0;
  std::ifstream("/data/params/d/IsOffroad").get(offroad);
  if (offroad != '1') return 2;

  auto runtime = zdl::DlSystem::Runtime_t::DSP;
  std::cout << "SNPE " << zdl::SNPE::SNPEFactory::getLibraryVersion().toString() << std::endl;
  if (!zdl::SNPE::SNPEFactory::isRuntimeAvailable(runtime)) {
    std::cerr << "DSP unavailable: " << zdl::DlSystem::getLastErrorString() << '\n';
    return 1;
  }
  std::cout << "DSP available, opening DLC" << std::endl;
  auto container = zdl::DlContainer::IDlContainer::open(argv[1]);
  if (!container) return 1;
  std::cout << "Building DSP network" << std::endl;
  auto net = zdl::SNPE::SNPEBuilder(container.get()).setRuntimeProcessor(runtime).setCPUFallbackMode(false).build();
  if (!net) {
    std::cerr << zdl::DlSystem::getLastErrorString() << '\n';
    return 1;
  }
  auto image_shape = net->getInputDimensions("input_img");
  auto calib_shape = net->getInputDimensions("calib");
  if (!image_shape || !calib_shape) return 1;
  auto &factory = zdl::SNPE::SNPEFactory::getTensorFactory();
  auto image = factory.createTensor(*image_shape);
  auto calib = factory.createTensor(*calib_shape);
  if (!image || !calib || image->getSize() != 1440 * 960 || calib->getSize() != 3) return 1;
  std::vector<unsigned char> frame(image->getSize());
  std::ifstream raw(argv[2], std::ios::binary);
  if (!raw.read(reinterpret_cast<char *>(frame.data()), frame.size()) || raw.peek() != EOF) return 2;
  std::transform(frame.begin(), frame.end(), image->begin(), [](unsigned char x) { return x / 255.f; });
  std::fill(calib->begin(), calib->end(), 0.f);
  zdl::DlSystem::TensorMap inputs, outputs;
  inputs.add("input_img", image.get());
  inputs.add("calib", calib.get());
  std::cout << "Executing DSP network" << std::endl;
  auto start = std::chrono::steady_clock::now();
  if (!net->execute(inputs, outputs)) {
    std::cerr << zdl::DlSystem::getLastErrorString() << '\n';
    return 1;
  }
  auto elapsed = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - start);
  auto names = outputs.getTensorNames();
  if (names.size() != 1) return 1;
  auto result = outputs.getTensor(names.at(0));
  if (!result || result->getSize() != 84 ||
      !std::all_of(result->begin(), result->end(), [](float x) { return std::isfinite(x); })) return 1;
  std::cout << "84 finite outputs, DSP execute wall time " << elapsed.count() << " ms\n";
}
