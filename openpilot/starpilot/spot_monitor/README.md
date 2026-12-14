# Visual adjacent-spot warnings

V-ASM uses the bundled **VASM QAT-trained ShuffleNetV2, 128×192, batch 2** on
Hexagon v65 through SNPE 1.61. All network layers execute on DSP with CPU
fallback explicitly disabled. There is no ONNX/OpenCV CPU network or CPU
confirmation pass. CPU work consists of frame copying, crop preparation, FP32
Softmax, temporal policy and publication. OpenCV uses one thread.

The model and required ARM64 runtime are in
`starpilot/assets/vision_models/vasm/`. `runtime.json` pins the worker and
libraries; the Python backend pins DLC size and SHA-256. Verified model bytes
are passed through a sealed Linux memfd and opened through SNPE's buffer API.
A persistent worker owns the network and a private FastRPC listener. Startup
and inference have bounded deadlines; failure closes both subprocesses and
publishes no evidence. Unsupported hardware or a missing/changed asset leaves
V-ASM unavailable. ARM binaries are shipped; a host build is unnecessary.

Input preparation matches training: project the saved polygon in float32,
extract an even NV12 region, convert to RGB, trim to the exact clipped polygon
bounding rectangle, mask black outside the polygon, mirror camera-left,
letterbox to 192×128 (AREA downsample, LINEAR upsample), divide by 255, then
normalize by `(0.485,0.456,0.406)` / `(0.229,0.224,0.225)`. Padding is black
before normalization. The runner consumes NHWC float32. Both configured sides
share a batch and source timestamp; a one-sided annotation duplicates its crop
but publishes only that side. Output is two binary logits per crop, with class
1 meaning car. Stable FP32 Softmax runs on CPU. No YOLO decoder is involved.

New/reset settings use VASM's tune-selected F0.5 policy: trigger 0.85, release
0.425, rising/falling EMA alpha 0.5/0.15 at 20 Hz, and 0.30 seconds above the
trigger to confirm. EMA uses source-time deltas. Inference starts every 100 ms
(10 Hz) and slows down after unusually long inference. Camera left still
maps to display right. Existing saved confidence values remain overrides;
release is half the configured trigger. The legacy JSON key `smoothSeconds`
now stores the warning-confirmation duration, shown as “Warning confirmation”
in settings. Existing saved bytes are not rewritten automatically.

The existing default-off feature settings and polygon editor control enablement.
The manager requires onroad state, an enabled valid `VASMPreferences` document,
and the model asset. An absolute `STARPILOT_VASM_MODEL_PATH` override must still
match the bundled model's exact identity. Valid CAN, Drive gear, fresh device
state and the existing cabin VisionIPC stream are required. The producer never
starts a camera or changes OEM blindspot signals, lane-change eligibility or
vehicle controls.

Frames must remain within **500 ms** of BOOTTIME end-of-frame before and after
inference. Paired clocks detect resume. Each side retains its original source
identity and three-second display expiry. Reconnect, stale authority, settings
changes and clock discontinuities clear policy state. Consumers validate the
model/settings identities, sessions, source times and expiry. Historical
curvature-only events cannot produce warnings.

## Building the worker

On AGNOS ARM64:

```
python -m openpilot.starpilot.spot_monitor.build_dsp_runner \
  --assets starpilot/assets/vision_models/vasm
```

The helper uses pinned SNPE 1.61 headers from Git, or an explicit `--headers`
include directory, and updates the runtime integrity manifest after building.
