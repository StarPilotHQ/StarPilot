import base64
import json
import pickle
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.starpilot.models import compile_plan, jetlink_adapter, laboratory, manager
from openpilot.starpilot.models.chronos_plan import MAGIC
from openpilot.starpilot.models.runtime_bridge import baked, native, plan

SPECS = {"new_img": (2, 4), "desire": (3,), "state_q": (3, 4)}


@pytest.fixture
def cpu_plan(tmp_path, monkeypatch):
  """A model with its own history, captured and saved the way compile_plan does it, on this machine's CPU."""
  from tinygrad import Context, Tensor, TinyJit
  from tinygrad.codegen import hcq2
  from openpilot.starpilot.models.runtime_bridge import execution

  def tensors(specs):
    return {name: Tensor(np.zeros(shape, dtype), device="CPU").realize() for name, (shape, dtype, _) in specs.items()}

  monkeypatch.setattr(hcq2, "hcq_fence", hcq2.hcq_fence)
  monkeypatch.setattr(plan, "DEVICE", "CPU")
  monkeypatch.setattr(plan, "_require_bounded_waits", lambda linear: None)
  monkeypatch.setattr(execution, "allocate_inputs", tensors)
  specs = {name: (shape, "float32", "CPU") for name, shape in SPECS.items()}
  outputs = {"outputs": ((1, 4), "float32", "CPU"), "next_state_q": ((3, 4), "float32", "CPU")}
  with Context(DEV="CPU:LLVM", IMAGE=0, FLOAT16=0):
    weights = Tensor(np.random.default_rng(3).standard_normal((4, 4), np.float32), device="CPU").realize()

    @TinyJit
    def run(output_buffers, new_img, desire, state_q):
      state = state_q[1:].cat(new_img.sum(0, keepdim=True)).contiguous()
      result = (state @ weights).sum(0, keepdim=True) * desire.sum()
      Tensor.realize(output_buffers["outputs"].assign(result), output_buffers["next_state_q"].assign(state))

    def call(jit, seed):
      rng = np.random.default_rng(seed)
      inputs = {name: Tensor(rng.standard_normal(shape, np.float32), device="CPU").realize() for name, shape in SPECS.items()}
      buffers = tensors(outputs)
      jit(output_buffers=buffers, **inputs)
      return {name: tensor.numpy().copy() for name, tensor in buffers.items()}

    with compile_plan.recorded_kernels() as kernels:
      for seed in range(3):
        call(run, seed)
    recorded, = kernels[run.captured.src[0]]
    path = tmp_path / "model"
    compile_plan.write_plan(path, run, recorded, {"metadata": {"metadata": {}}, "input_specs": specs, "output_specs": outputs})
    yield path, lambda jit: [call(jit, seed) for seed in (7, 8)], run


def test_saved_plan_gives_the_captured_outputs(cpu_plan):
  path, outputs, captured = cpu_plan
  data = path.read_bytes()
  assert data.startswith(MAGIC)
  loaded = plan.load(data)
  assert loaded["input_specs"]["state_q"] == ((3, 4), "float32", "CPU")
  expected, actual = outputs(captured), outputs(loaded["run"])
  assert not np.array_equal(expected[0]["outputs"], expected[1]["outputs"])
  for before, after in zip(expected, actual, strict=True):
    np.testing.assert_equal(after, before)


def rewritten(data, change):
  end = 16 + int.from_bytes(data[8:16], "little")
  header = json.loads(data[16:end])
  change(header["parts"][0]["header"])
  raw = json.dumps(header).encode()
  return MAGIC + len(raw).to_bytes(8, "little") + raw + bytes(-(16 + len(raw)) % 256) + data[end + -end % 256:]


@pytest.mark.parametrize("change", [
  lambda part: part["input_names"].reverse(),
  lambda part: part["inputs"][0].update(numel=part["inputs"][0]["numel"] + 1),
  lambda part: part["buffers"][0].update(device="AMD"),
  lambda part: part["calls"][0]["target"].update(device="AMD"),
  lambda part: part["calls"][0].update(kind="unknown"),
  lambda part: part["inputs"][-1].update(slot=-1),
  lambda part: part["returns"].update(kind="Tensor"),
])
def test_plan_must_match_its_declared_contract(cpu_plan, change):
  data = cpu_plan[0].read_bytes()
  plan.load(rewritten(data, lambda part: None))
  with pytest.raises(ValueError):
    plan.load(rewritten(data, change))


def test_every_submission_must_use_the_bounded_wait(monkeypatch):
  from tinygrad.codegen import hcq2, to_program
  from tinygrad.device import Device
  from tinygrad.dtype import dtypes
  from tinygrad.uop.ops import Ops, UOp

  def host_calls():
    fence = hcq2.make_fence({"QCOM": UOp.alloc((4,), dtypes.u64, device="QCOM", name="slots")}, {"QCOM": 1})
    return {u.arg.code for u in fence.toposort(enter_calls=True) if u.op is Ops.NATIVE}

  monkeypatch.setattr(hcq2, "hcq_fence", hcq2.hcq_fence)
  assert "clock_gettime" in host_calls()
  slot, timeline = (UOp.param(index, dtypes.u64, 1, "CPU") for index in range(2))

  def submission():
    program = to_program(hcq2.hcq_fence(slot, timeline).body, Device["CPU"].renderer)
    return SimpleNamespace(without_after=program.call(slot, timeline, hcq=hcq2.HCQInfo(("QCOM",))))

  stock = submission()
  plan._bound_waits()
  assert host_calls() == {"starpilot_bounded_wait"}
  bounded = submission()
  plan._require_bounded_waits(SimpleNamespace(src=[bounded]))
  for submissions in ([], [stock], [bounded, stock]):
    with pytest.raises(ValueError, match="submission"):
      plan._require_bounded_waits(SimpleNamespace(src=submissions))


SMALL = manager.RuntimeSelection("test-one", Path("/model"), "v16", small_sha256="1" * 64)


@pytest.mark.parametrize("other,native_runtime", [
  (None, True), ("no build", False), ("big", False), ("randomizer", False), ("laboratory", False), ("jetlink", False), ("jetlink wifi", False),
])
def test_native_runtime_drives_a_downloaded_small_model_with_a_native_build(monkeypatch, other, native_runtime):
  from openpilot.common import hardware

  calls = []
  prefs = {"small": "test-one", "big": "big" if other == "big" else "", "randomizer": other == "randomizer"}
  monkeypatch.setattr(hardware, "AGNOS", True)
  monkeypatch.setattr(hardware.HARDWARE, "get_device_type", lambda: "mici")
  monkeypatch.setattr(manager, "preferences", lambda root: prefs)
  monkeypatch.setattr(manager, "native_selection", lambda model_id, root: None if other == "no build" else SMALL)
  monkeypatch.setattr(jetlink_adapter, "link_on", lambda: other == "jetlink")
  monkeypatch.setattr(jetlink_adapter, "link_set", lambda: other in ("jetlink", "jetlink wifi"))
  monkeypatch.setattr(laboratory, "configuration", lambda root: {"enabled": other == "laboratory"})
  monkeypatch.setattr(native, "_download", None)
  monkeypatch.setattr(native.runtime, "selected_legacy", lambda: False)
  monkeypatch.setattr(native.runtime, "prepare", lambda role: calls.append("legacy"))
  monkeypatch.setattr(native, "activate", lambda role: calls.append("native"))
  assert native.prepare("driving") is native_runtime
  assert calls == ["native" if native_runtime else "legacy"]
  assert native.selected_download() == (SMALL if native_runtime else None)


class Inference:
  def __init__(self, model, warp, image, hosts):
    self.hosts, self.fail = hosts, model.get("fail")

  def enqueue(self, **frames):
    pass

  def read(self):
    if self.fail:
      raise ValueError("Nonfinite native model output")
    return np.zeros(4, np.float32)

  def reset(self):
    pass


@pytest.fixture
def driving(monkeypatch):
  from openpilot.starpilot.models import personality_inputs, runner

  def model(inputs, **extra):
    slices = base64.b64encode(pickle.dumps({"action": slice(0, 4)})).decode()
    return {"input_specs": {name: (shape, "float32", "QCOM") for name, shape in inputs.items()} | {"new_img": ((2, 6, 128, 256), "uint8", "QCOM")},
            "output_specs": {"next_state_q": None}, "metadata": {"metadata": {"output_slices": slices}}, **extra}

  common = {"desire": (8,), "traffic_convention": (1, 2), "action_t": (1, 2), "state_q": (4,)}
  download = model(common | {"longitudinal_personality": (1, 3), "prev_action": (1, 2)})
  parsed = {name: np.zeros(1) for name in runner.REQUIRED_OUTPUTS}
  monkeypatch.setattr(baked, "NativeInference", Inference)
  monkeypatch.setattr(baked, "warp_for", lambda *args: None)
  monkeypatch.setattr(baked, "load", lambda name: (model(common), "scarab receipt"))
  monkeypatch.setattr(baked, "load_download", lambda selection: (download, "download receipt"))
  monkeypatch.setattr(baked, "selected_download", lambda: SMALL)
  monkeypatch.setattr(runner.CatalogModelState, "_parse", lambda self, outputs: dict(parsed))
  entry = SimpleNamespace(id="long", input="longitudinal_personality", options=[SimpleNamespace(value=(1, 0, 0))])
  monkeypatch.setattr(personality_inputs, "personality_inputs", lambda model_id, root=None: (entry,) if model_id == "test-one" else ())
  return SimpleNamespace(start=lambda: baked.driving(1344, 760), download=download)


def test_downloaded_model_gets_every_input_it_declares(driving):
  model, receipt = driving.start()
  assert (model.model_id, model.behavior_version, receipt) == ("test-one", "v16", "download receipt")
  assert set(model.npy) == {"desire", "traffic_convention", "action_t", "longitudinal_personality", "prev_action", "M_inv"}
  assert [entry.input for entry in model.personality_inputs] == ["longitudinal_personality"]
  inputs = {"desire_pulse": np.zeros(8, np.float32), "longitudinal_personality": np.array([[0, 1, 0]], np.float32),
            "prev_action": np.array([.5, .25], np.float32), "traffic_convention": np.array([0, 1]), "speed_limit": np.ones(5)}
  model.run({"img": None, "big_img": None}, dict.fromkeys(("img", "big_img"), np.eye(3)), inputs)
  hosts = model.graph.hosts
  np.testing.assert_array_equal(hosts["longitudinal_personality"], [[0, 1, 0]])
  np.testing.assert_array_equal(hosts["prev_action"], [[.5, .25]])
  np.testing.assert_array_equal(hosts["traffic_convention"], [[0, 1]])


@pytest.mark.parametrize("damage", [
  lambda download: download.update(fail=True),
  lambda download: download["metadata"]["metadata"].update(view="wide"),
  lambda download: download["metadata"]["metadata"].update(output_slices=base64.b64encode(pickle.dumps({"plan": slice(0, 4)})).decode()),
  lambda download: download["metadata"]["metadata"].update(output_slices=base64.b64encode(pickle.dumps(Path("/"))).decode()),
])
def test_unusable_download_runs_the_bundled_model(driving, damage):
  damage(driving.download)
  model, receipt = driving.start()
  with pytest.raises((ValueError, pickle.UnpicklingError)):
    baked.small(1344, 760, SMALL)
  assert (model.model_id, receipt) == (manager.DEFAULT_SMALL, "scarab receipt")
  assert set(model.npy) == {"desire", "traffic_convention", "action_t", "M_inv"}


def test_small_nav_gets_its_map_inputs_held_turns_and_framing(driving, monkeypatch):
  graph = driving.download
  graph["input_specs"] = {name: graph["input_specs"][name] for name in ("desire", "traffic_convention", "action_t", "state_q", "new_img")}
  graph["input_specs"] |= {"nav_map": ((1, 3, 4, 4), "float32", "QCOM"), "navigation": ((1, 45), "float32", "QCOM")}
  graph["metadata"]["metadata"].update(nav_mode="around_car", sbigmodel_fl="260.0", sbigmodel_cy="151.8")
  monkeypatch.setattr(baked, "load", lambda name: (graph, name))
  model, receipt = baked.driving(1344, 760, "small-nav")
  assert (model.model_id, receipt) == ("small-nav", "small-nav")
  assert set(model.npy) == {"desire", "traffic_convention", "action_t", "nav_map", "navigation", "M_inv"}
  assert model.wide_calib.shape == (3, 3)
  desire = np.zeros(8, np.float32)
  desire[[1, 3]] = 1
  inputs = {"desire_pulse": desire, "navigation": np.ones((1, 45), np.float32)}
  for held in (1, 0):
    model.run({"img": None, "big_img": None}, dict.fromkeys(("img", "big_img"), np.eye(3)), inputs)
    np.testing.assert_array_equal(model.graph.hosts["desire"], [0, 1, 0, held, 0, 0, 0, 0])
  assert model.graph.hosts["navigation"].all()
  del graph["metadata"]["metadata"]["nav_mode"]
  with pytest.raises(ValueError):
    baked.driving(1344, 760, "small-nav")
