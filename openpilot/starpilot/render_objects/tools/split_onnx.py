#!/usr/bin/env python3
"""Split the road detector ONNX into sequential pieces of about equal GPU work, so render_objectsd can run it a
few milliseconds at a time between driving frames. Each piece reads only names that earlier pieces (or the input)
produced. Compile every piece with the recipe in receipt.json.

  split_onnx.py TRY_THIS_FIRST_v52_320x544.onnx 16 out/
"""
import argparse
import json
from pathlib import Path

import numpy as np
import onnx
from onnx import helper, shape_inference

JOIN_OPS = ("Mul", "Add", "Concat", "Relu")


def split(src: Path, parts: int, out: Path) -> list[dict]:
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
  for k in range(1, parts):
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
    writes = [t for t in carried if t in made] + [t for t in carried if t not in made and t in reads]
    used = {x for n in nodes for x in n.input if x in weights}
    sub = helper.make_graph(nodes, f"part{len(pieces)}", [values[t] for t in reads], [values[t] for t in writes],
                            [w for w in graph.initializer if w.name in used])
    piece = helper.make_model(sub, opset_imports=model.opset_import, ir_version=model.ir_version)
    onnx.checker.check_model(piece)
    path = out / f"part{len(pieces)}.onnx"
    onnx.save(piece, path)
    pieces.append({"onnx": path.name, "inputs": reads, "outputs": writes})
  return pieces


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("onnx", type=Path)
  parser.add_argument("parts", type=int)
  parser.add_argument("out", type=Path)
  args = parser.parse_args()
  args.out.mkdir(parents=True, exist_ok=True)
  pieces = split(args.onnx, args.parts, args.out)
  (args.out / "pieces.json").write_text(json.dumps(pieces, indent=1))
  print(json.dumps(pieces, indent=1))
