# DSP inference on the comma 3X

Notes and tools for running StarPilot's vision models on the SDM845 cDSP (Hexagon v65) with SNPE. This branch targets AGNOS 20.8.3, and the CPU-confirmation results below were measured on it. The probe, CPU baseline, smoke tests and earlier replays were measured on AGNOS 20.6.1. AGNOS 20.8.3 still has no OpenCL library, so SNPE's GPU runtime isn't an option.

## What this branch adds

- **Runtime:** the SNPE 1.61 and FastRPC libraries, the v65 skeleton and an ARM64 `vision_runner` in `starpilot/assets/vision_models`, plus the sign DLCs, CPU decoders and `manifest.json` in `signs/`. `.gitattributes` marks the binaries `-text`.
- **`vision_runner`** (`tools/dsp/vision_runner.cc`): one persistent worker per model. `vision_runner [--driving] MODEL OUTPUT...` prints one line of tensor sizes, then reads NHWC float32 inputs on stdin and writes the float32 outputs to stdout. `vision_runner --listener` hosts the FastRPC listener.
- **`ReplayNet`** (`openpilot/starpilot/vision_dsp.py`): wraps a worker in OpenCV's `setInput`/`forward` interface. It checks the DLC hash and the worker's tensor sizes, converts between NCHW and NHWC, runs an optional ONNX decoder on the outputs, and times out after 10 s at startup or 1 s per forward.
- **Opt-in:** the `SignReaderOnDSP` param (default off), shown as Run Sign Reader on DSP in both developer settings layouts and in Galaxy. `STARPILOT_SIGNS_DSP=1` and `STARPILOT_DRIVING_DSP_DIR` do the same from the environment.
- **Manager:** a `vision_dsp_listener` process runs `vision_runner --listener` while the sign reader is selected for the DSP and the vision producer is running. It is disabled on PC.
- **Producer:** `producer.py` creates `DrivingSignNetworks` (`speed_limits/vision/dsp.py`) and installs it on the sign core. It installs again when the reader switches between joint and STOP-only mode, and closes the workers when the core fails. `dsp.py` pins the manifest hash, and the manifest pins each DLC and decoder.
- **Tools** (`tools/dsp`): the probe, graph preparation, detector split, calibration, manifest, replay and runner build scripts described below.

## Offroad probe

SNPE 1.61.0.3358 ran the old quantized driver-monitoring model on a saved driver-camera frame, with CPU fallback turned off. All 84 outputs were finite. Over three fresh launches the execute call took 27.0, 28.3 and 27.2 ms, not counting listener startup or model load.

Two things are needed before SNPE will use the cDSP:

- **A FastRPC listener.** Without the default listener, SNPE hangs for 60 seconds in its DSP availability check. Start the matching listener before SNPE.
- **`/` in the DSP library path.** The firmware asks for its signed v65 skeleton by absolute path, and FastRPC prepends its search directories to it.

Missing optional testsig files are logged on every run, including runs that work.

### Reproduce

From the repository root, run `python3 tools/dsp/prepare_probe.py <new-directory>`. It copies the six runtime libraries from the bundled vision assets and checks the reference DLC against its old Git LFS pointer. To use other libraries, pass `--rpc /path/to/libcdsprpc.so` with the matching listener in the same directory.

| Library | SHA-256 |
| --- | --- |
| libcdsprpc.so | 0b8494d6dc3423c0af53377b902c927e52a924f23e64e8ff21baee63c4a335a9 |
| libcdsp_default_listener.so | 9388de84cd804e3c74de51b911e52f5533c313c8b40502caf99a82759f7a5be2 |

Copy the directory to the device and add one 1440×960 8-bit luma frame from a recording as `frame.raw`. Then, parked and offroad, run this from that directory as `comma`:

```sh
clang++ -std=c++14 -Ithird_party/snpe/include probe.cc -L. -lSNPE -o probe
./run_probe.sh
```

`run_probe.sh` runs the ARM64 listener in a temporary process and stops it when the probe exits. Older AGNOS images shipped the listener as a 32-bit daemon; only the ARM64 libraries, the existing DSP firmware and the model are needed here.

## CPU baseline

Measured offroad at `949e4a9638`, single-threaded OpenCV, on the first 32 decoded 1344×760 frames of one segment. Medians skip the first two frames and exclude video decoding. V-ASM used saved side annotations and rebuilt NV12 frames.

| Path | Median network time | Median other work |
| --- | ---: | ---: |
| V-ASM | 346.5 ms | 7.6 ms (crop, normalize, setInput) |
| Sign reader | 326.0 ms (detector and classifier forwards) | 30.6 ms (rest of `observe`) |

## V-ASM

V-ASM runs only on the DSP, with its own pinned SNPE runtime, worker and model under `starpilot/assets/vision_models/vasm`. See `openpilot/starpilot/spot_monitor/dsp.py`, `dsp_runner.cc` and `build_dsp_runner.py`. The older three-class conversion, its CPU-confirmation hybrid, shadow mode, calibration scripts and `v_asm_axis.dlc` are in Git history before the commit that added that runtime.

## Converting StarPilot models

Convert with the [SNPE 1.59.0.3230 SDK](https://github.com/augsh/snpe/tree/d029f5972657b3c1ead215b9438dcc8bd85d2ed6) (Python 3.6, ONNX 1.11, Linux x86-64). Its DLCs run on the device's 1.61.0.3358 runtime. Keep the SDK outside this tree.

1. Run `prepare_onnx.py SOURCE OUTPUT` with Python 3.11, onnxsim 0.4.36, ONNX 1.16 and ONNX Runtime. It rewrites the graph for the 1.59 importer:
   - simplifies the graph with onnxsim, which folds the fixed-shape math
   - replaces HardSigmoid with multiply, add and clip
   - replaces Softplus with `relu(x) + log(1 + exp(-|x|))`, which doesn't overflow for large inputs
   - moves Split sizes from an input to the attribute the importer expects, and drops Reshape's `allowzero` (it rejects `allowzero=1`)
   - sets the opset to 11
   - for the numeric classifier, adds the `/model.10/linear/Gemm` logits as an output, since the reader asks for them by name
   - for the identity verifier, folds the RGB-to-BGR gather into the normalization constants and first convolution weights (the importer dropped it), and turns each spatial ReduceMean into GlobalAveragePool and Flatten (the v65 reduction was wrong)

   The detector ONNX in the tree uses opset-24 fused Swish, which onnxsim can't load. Prepare the opset-12 graph from before that change (`cdb71134e9^`) instead; its weights are identical.
2. For each sign detector, run `split_sign_detector.py OUTPUT FEATURES DECODER --features` in the same environment, and convert FEATURES to a DLC. FEATURES runs the backbone and ends at the input of each head's last convolution. DECODER is an ONNX graph that OpenCV runs on the CPU: it takes those feature maps (NCHW) and the preprocessed image as `images` for STOP rejection, runs the final convolutions in float, and returns the same outputs as the original detector. Keeping the final convolutions in float keeps the detector scores close to OpenCV's.
3. In the SDK environment, from the calibration directory, run `snpe-onnx-to-dlc -i INPUT.onnx -o MODEL.dlc` and then `snpe-dlc-quantize --input_dlc MODEL.dlc --input_list input_list.txt --output_dlc MODEL_q.dlc --axis_quant --bias_bitwidth 32`. Build the calibration inputs with the model's own production preprocessing. For the sign detector, `sign_calibration.py` saves them from road video.
4. With the offroad listener running, check the DLC with `snpe-net-run --use_dsp --container MODEL_q.dlc --input_list TEST_INPUTS --set_output_tensors OUTPUT_NAMES`. List every output you need, including intermediate classifier logits, because SNPE's default output list leaves some heads out. The SNPE diagnostic log shows whether the layers ran on the DSP.

Single-input SNPE inference times on AGNOS 20.6.1, not counting CPU preprocessing, decoding or later model calls:

| Model | Inference |
| --- | ---: |
| V-ASM | 20.9 ms |
| Joint speed and STOP heads | 25.1 ms |
| STOP-only heads | 14.4 ms |
| Numeric speed classifier | 6.4 ms |
| Sign identity verifier | 6.5 ms |

## Offroad replay

Build the worker in the device staging directory:

```sh
clang++ -O2 -std=c++14 -Ithird_party/snpe/include vision_runner.cc -L. -lSNPE -ldl -o vision_runner
```

Put the detector feature DLCs and their decoders in STAGE. On the conversion host, write the manifest from the split feature graphs, then copy it to the device with the models:

```sh
python tools/dsp/sign_manifest.py STAGE SPLIT_GRAPH_DIR
```

On the device, replay saved road images from one segment in order, giving the time between samples in seconds. The replay runs the DSP detector without CPU confirmation, so it shows where the detector alone differs from OpenCV.

```sh
PYTHONPATH=/data/openpilot ./with_listener.sh /usr/local/venv/bin/python replay_signs.py manifest.json signs.json --interval 0.5 frames/*.png
```

## Sign reader: DSP detector, CPU decisions

The detector runs on the DSP and does most of the work. The numeric classifier and identity verifier stay on OpenCV; they only run on detector proposals, so they cost little, and they keep the reader's confidence gates exactly as they are on the CPU.

The detector DLCs use `--axis_quant --bias_bitwidth 32`, calibrated on 4,700 detector inputs from four recorded routes. The DSP clears frames with nothing in them, and OpenCV makes every decision:

- If any decoded speed, small-sign or STOP score reaches 0.5, that detector pass and the rest of the frame run on OpenCV. STOP boxes need 0.6, so every STOP decision comes from OpenCV.
- A speed reading from a frame that stayed on the DSP is redone on OpenCV.
- The frame after OpenCV sees a score of 0.5 or more skips the DSP, so a sign in view doesn't pay for both detectors every frame.

Results on a parked SDM845 with OpenCV's default threads:

| Test | Decisions changed | DSP vs CPU |
| --- | --- | --- |
| Maintainers' sign bench, joint and STOP-only, CPU and DSP runs alternated | none | frame p95 434–444 vs 510–602 ms; clip p95 274–280 vs 284–357 ms; mean per input 195–200 vs 303–346 ms |
| 3,600 frames from 30 held-out segments of four routes (every tenth frame) | one: OpenCV read 45 at 0.56 confidence, the DSP frame did not | median 73 vs 311 ms; p95 464 vs 664 ms; mean 124 vs 389 ms; 6.6% of frames went to OpenCV |

Most bench inputs contain signs, so the bench is close to the worst case for this design. Next: paced producer timing with V-ASM and controls running.

## Driving setup on this branch

Build the ARM64 `vision_runner` with `python3 tools/dsp/build_runner.py` from the repository root. It needs Docker and the SNPE headers from the pinned historical revision. The build from 2026-11-30 (SHA-256 `8d60ee27d59dc0f7a060f8247e1360749602dd6cfb9b06ffda8bfc0084b80d49`) ran the joint and STOP-only sign paths on a parked AGNOS 20.6.1 device and on AGNOS 20.8.3 for the bench runs above. The manager only starts the listener when the staged directory contains `vision_runner`.

The sign reader uses OpenCV by default. To try the DSP, turn on Run Sign Reader on DSP, or set `STARPILOT_SIGNS_DSP=1` and an absolute `STARPILOT_DRIVING_DSP_DIR` in the manager environment. Both are read at process start. The existing sign settings still decide whether the producer runs at all.

The DSP worker loads on a background thread, and the detector uses OpenCV until it is ready. If the worker fails, the producer switches to OpenCV for good and reruns the current forward on the same input. Killing the worker on a parked device fell back on the same frame. Switching modes still builds and checks the CPU networks synchronously.

## Licensing and provenance

The bundled SNPE 1.61 ARM64 libraries and v65 skeleton are comma's, from `third_party/snpe` in openpilot at `8b4ddc987ffe67e1a45b118996ad0c2d1c2999d7`, byte for byte. The staging helper reads the matching headers from that revision. The FastRPC host libraries come from comma's AGNOS sysroot (hashes above). The parked review build of the worker used Ubuntu clang 20.1.2 on AGNOS 20.6.1.

The DLCs and decoders are converted from this repository's ONNX files. V-ASM, the joint detector and the value classifier list Ultralytics and AGPL-3.0 in their metadata. The STOP-only projection comes from the detector and has no license metadata of its own. The identity network is Apache-2.0 and ships with its [source notice](../../openpilot/starpilot/speed_limits/vision/assets/traffic_sign_identity.LICENSE). See the [model provenance record](../../openpilot/starpilot/speed_limits/vision/assets/PROVENANCE.md) for how the models were derived and what obligations carry over. The sign manifest pins the sign model hashes; V-ASM is pinned in `spot_monitor/inference.py` and `vasm/runtime.json`. Rebuilding the exact calibrated binaries needs the original calibration inputs.
