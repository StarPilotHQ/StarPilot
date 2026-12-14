#!/usr/bin/env python3
"""Split the road detector ONNX into sequential pieces of about equal GPU work, so render_objectsd can run it a
few milliseconds at a time between driving frames. Each piece reads only names that earlier pieces (or the input)
produced. Use each piece's recipe in receipt.json when present, otherwise the top-level recipe.

  split_onnx.py TRY_THIS_FIRST_v52_320x544.onnx 16 out/
"""
import argparse
import hashlib
import tempfile
import json
from pathlib import Path

import numpy as np
import onnx
from onnx import helper, shape_inference

JOIN_OPS = ("Mul", "Add", "Concat", "Relu")


def split(src: Path, parts: int, out: Path, *, receipt: dict | None = None) -> list[dict]:
  model = shape_inference.infer_shapes(onnx.load(src))
  graph = model.graph
  values = {v.name: v for v in list(graph.value_info) + list(graph.input) + list(graph.output)}
  dims = {k: [d.dim_value for d in v.type.tensor_type.shape.dim] for k, v in values.items()}
  weights = {i.name: i for i in graph.initializer}
  cost = []
  for node in graph.node:
    work = 0
    if node.op_type == "Conv":
      work = np.prod(dims[node.output[0]][1:]) * np.prod(weights[node.input[1]].dims[1:])
    work += sum(np.prod(dims.get(o, [0])) for o in node.output) * 8
    cost.append(work)
  total = np.cumsum(cost)
  made_at = {o: i for i, node in enumerate(graph.node) for o in node.output}
  last_read = {x: i for i, node in enumerate(graph.node) for x in node.input if x and x not in weights}
  outputs = [o.name for o in graph.output]

  def live_after(i: int) -> list[str]:
    return [t for t, at in made_at.items() if at <= i and (last_read.get(t, -1) > i or t in outputs)]

  cuts = []
  if receipt is not None:
    cuts = receipt["split"]
    if (not isinstance(cuts, list) or len(cuts) != parts - 1 or len(receipt["pieces"]) != parts or
        any(type(i) is not int or not 0 <= i < len(graph.node) - 1 for i in cuts) or sorted(set(cuts)) != cuts):
      raise ValueError("invalid detector cuts")
  for k in range(1, parts if receipt is None else 1):
    target = total[-1] * k / parts
    near = [i for i in range(len(graph.node)) if abs(total[i] - target) < total[-1] * 0.04 and graph.node[i].op_type in JOIN_OPS]
    cuts.append(min(near, key=lambda i: (len(live_after(i)), abs(total[i] - target))))
  bounds = [-1, *cuts, len(graph.node) - 1]
  pieces = []
  for a, b in zip(bounds, bounds[1:], strict=False):
    nodes = list(graph.node[a + 1:b + 1])
    reads = [graph.input[0].name] if a == -1 else live_after(a)
    reads = [t for t in reads if any(t in n.input for n in nodes)]
    made = {o for n in nodes for o in n.output}
    carried = live_after(b) if b < len(graph.node) - 1 else outputs
    writes = [t for t in carried if t in made]
    # The student runner retains preceding buffers by name across calls.
    if receipt is None:
      writes.extend(t for t in carried if t not in made and t in reads)
    else:
      row = receipt["pieces"][len(pieces)]
      if reads != row["inputs"] or writes != row["outputs"]:
        raise ValueError("piece interface mismatch")
    used = {x for n in nodes for x in n.input if x in weights}
    sub = helper.make_graph(nodes, f"part{len(pieces)}", [values[t] for t in reads], [values[t] for t in writes],
                            [w for w in graph.initializer if w.name in used])
    piece = helper.make_model(sub, opset_imports=model.opset_import, ir_version=model.ir_version)
    onnx.checker.check_model(piece)
    path = out / f"part{len(pieces)}.onnx"
    onnx.save(piece, path)
    pieces.append({"onnx": path.name, "inputs": reads, "outputs": writes})
  return pieces


def reproduce(src: Path, parts: int, out: Path, receipt: dict) -> list[dict]:
  if hashlib.sha256(src.read_bytes()).hexdigest() != receipt["source_sha256"]:
    raise ValueError("detector source mismatch")
  if any(out.iterdir()):
    raise ValueError("reproduction requires an empty output directory")
  with tempfile.TemporaryDirectory(dir=out) as folder:
    tmp = Path(folder)
    pieces = split(src, parts, tmp, receipt=receipt)
    for piece, row in zip(pieces, receipt["pieces"], strict=True):
      if hashlib.sha256((tmp / piece["onnx"]).read_bytes()).hexdigest() != row["onnx_sha256"]:
        raise ValueError("piece mismatch, check ONNX version and source")
    for piece in pieces:
      (tmp / piece["onnx"]).rename(out / piece["onnx"])
    return pieces


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("onnx", type=Path)
  parser.add_argument("parts", type=int)
  parser.add_argument("out", type=Path)
  parser.add_argument("--receipt", type=Path, help="reproduce pinned student cuts and verify all ONNX hashes")
  args = parser.parse_args()
  args.out.mkdir(parents=True, exist_ok=True)
  if args.receipt:
    pieces = reproduce(args.onnx, args.parts, args.out, json.loads(args.receipt.read_bytes()))
  else:
    pieces = split(args.onnx, args.parts, args.out)
  (args.out / "pieces.json").write_text(json.dumps(pieces, indent=1))
  print(json.dumps(pieces, indent=1))
