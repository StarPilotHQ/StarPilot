# Driving models

Model Manager installs the versioned catalog into `/data/models/v26`. Downloads use the catalog's declared size and SHA-256, publish atomically, and share progress and cancellation between Galaxy and the native menus. Small and Chestnut selections take effect when modeld next starts. Randomization chooses only installed, verified models for the available hardware and respects exclusions; favorites are a separate browsing preference.

Catalog behavior versions describe model inputs and outputs. The artifact ABI and compiler revision separately identify runtime compatibility. Existing compiled artifacts can be migrated when their kernels and state can be preserved and verified; changing the version label alone does not establish compatibility. Unavailable catalog entries cannot be downloaded or selected.

`modeld` records the loaded artifact digest, process identity, variant, and fallback reason in a bounded volatile receipt. Status requires a matching running process and fresh valid model outputs before reporting an active model. A failed Chestnut load falls back to the initialized small runner. Artifact integrity and bench inference do not establish on-road driving quality.

## Personality inputs

A model with an input that should follow the driving personality describes it in its manifest row under `personality_inputs`, a list with one entry per input:

```json
"personality_inputs": [
  {
    "id": "longitudinal",
    "name": "Longitudinal Version",
    "input": "longitudinal_personality",
    "options": [
      {"id": "light_speed_2", "name": "Light Speed 2", "value": [1, 0, 0]},
      {"id": "light_speed", "name": "Light Speed", "value": [0, 1, 0]}
    ],
    "personalities": {
      "aggressive": "light_speed_2",
      "standard": "light_speed",
      "relaxed": "light_speed",
      "traffic": "light_speed_2"
    }
  }
]
```

`input` names the model's own input and each option's `value` fills it, so every option needs the same number of values as the input. `personalities` picks an option for each personality; without `traffic`, Traffic mode uses the aggressive one. `name` labels the row under **Driving Model** on the Aggressive, Standard, Relaxed, and Traffic pages, where a driver can override the model's choice while driving. Another input needs only another entry.

Overrides are saved in `ModelPersonalityInputs` by model, entry `id`, and personality, and store the option's `id`. Names can change after release; changing an `id` drops the overrides that used it. Safe Mode ignores overrides.

An entry that is malformed, names an input `modeld` already fills, or does not match the loaded model is dropped on its own: it has no row and its input stays at zero. Models without the key are unchanged. Model Laboratory pairs do not use personality inputs. `modeld` logs the running model's options in use as a `modeld.personality_inputs` event on `modelIdentity`, on every change and every five seconds. `ModelPersonalityInputs` itself is not logged, because it also holds the choices saved for other models.

## Native builds

StarPilot carries two tinygrad versions. The bundled Scarab and driver monitoring run on `tinygrad_repo`; the catalog's builds run on the older one they were compiled with, because a pickled build only loads on the tinygrad that made it. A small model can also list a native build, which runs on `tinygrad_repo`. It uses sunnypilot's compiled plan format, a JSON header followed by GPU kernels and weights, so a tinygrad update can need changes to `runtime_bridge/plan.py` but no recompiled models.

The native build goes beside the ordinary one, which stays the entry's main artifact:

```json
"native_artifact": {
  "artifact_format": "sunny_plan_qcom_v1",
  "artifact_sha256": "...",
  "artifact_size": 89746046,
  "artifact_chunk_count": 2
}
```

The file is `<id>_driving_native_tinygrad.pkl`, next to `<id>_driving_tinygrad.pkl`. Downloading the model gets both, and still installs the ordinary one if the native file can't be downloaded. `modeld` uses the native build when the small model drives alone. With a big model, Model Laboratory, the randomizer or Jetlink on, or without a valid native file, it uses the ordinary build. If a native build fails to load, `modeld` runs Scarab for that drive and records `selected-load-failed`.

To make one, run `scripts/model_compiler.py --native --model <id> --version <version>` on a parked comma. It needs a `driving_supercombo.onnx` that takes `new_img` and keeps its history in inputs with matching `next_` outputs. Other models need a new ONNX export first. The compiler checks that the finished file gives exactly the same outputs, then starts it the way `modeld` does at both camera sizes.

## Model Laboratory

Laboratory artifact management uses separate AMD variants of small models. A standard on-device artifact or a Chestnut-class large model cannot substitute for one. The manifest declares each variant under `accelerator_artifacts.amd`, with `execution_device: "AMD"`, the current `compiler_revision`, and the same artifact format, digest, size, and chunk-count fields as ordinary catalog artifacts. Files are named `<id>_driving_amd_tinygrad.pkl` under the model's existing catalog directory. Deleting an AMD variant preserves the ordinary on-device model.

The Galaxy page and parked configuration owner are available. The standalone pair runner verifies both AMD artifacts, shares compatible camera preprocessing, keeps each model's state separate, and rejects the whole frame if either role fails. It decodes each model's own action units before choosing lateral curvature and longitudinal acceleration/stopping. The compositor assigns lateral geometry and the corresponding plan columns to the lateral model, and leads, scene metadata, and current-frame pose to the longitudinal model.

Paired inference is not integrated into modeld yet, so production reports `runtimeSupported: false` and rejects enabling a pair. Completing it requires two verified AMD small-model variants, modeld loading/fallback and fresh pair status, then a Chestnut bench run covering real shared-warp execution, memory, timing and driver monitoring coexistence. CPU state-isolation and mocked frame tests do not qualify the AMD pair.

Jetlink is a separate remote model connection for comma 3X and comma 4. In Galaxy
Model Manager, choose **Off**, **USB computer**, or **iPhone / iPad** while parked.
Off is the default. USB covers supported Jetson, Mac, Windows, Linux, and Android hosts;
iPhone uses the direct USB connection. Chestnut takes precedence when fitted.
Wireless Android Auto can remain enabled.

Use a USB 3 data cable and separate power, and set up both devices online while
parked. Keep the computer awake; keep the iPhone app open and unlocked. Follow
[the StarPilot JetLink setup guide](JETLINK.md)
for the host installation and model preparation. Galaxy shows connection and
preparation progress; **prepared** does not mean the remote model is driving.
Small/Chestnut catalog selections and their defaults remain separate. Phone
charging over USB is optional and starts off.

For a remote model switch, fully disengage cruise and any lateral control that
stays on without cruise. Wait for Galaxy's fresh **Active · Jetlink remote model**
status before engaging again. A lost or stalled link falls back to the local
Small model and stays engaged with a **Big Model Lost** warning; remain ready to
take over while its behavior changes.
