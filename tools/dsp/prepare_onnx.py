"""Prepare the StarPilot vision graphs for the SNPE 1.59 ONNX importer."""

import argparse
from pathlib import Path

import numpy as np
import onnx
from onnx import helper, numpy_helper
from onnxsim import simplify


def prepare_identity(graph):
  # SNPE 1.59 drops the RGB-to-BGR gather when it precedes normalization.
  # Express normalization in RGB order and permute the first convolution's inputs.
  gather, scale, subtract, divide, conv = graph.node[:5]
  initializers = {v.name: v for v in graph.initializer}
  gather_attrs = {a.name: helper.get_attribute_value(a) for a in gather.attribute}
  if ([n.op_type for n in (gather, scale, subtract, divide, conv)] != ["Gather", "Mul", "Sub", "Div", "Conv"]
      or gather_attrs.get("axis") != 1
      or not np.array_equal(numpy_helper.to_array(initializers[gather.input[1]]), [2, 1, 0])
      or any(n.input[0] != prev.output[0] for n, prev in zip((scale, subtract, divide, conv), (gather, scale, subtract, divide), strict=True))):
    raise ValueError("Unexpected sign identity normalization graph")
  for name in (subtract.input[1], divide.input[1], conv.input[1]):
    tensor = initializers[name]
    values = numpy_helper.to_array(tensor)
    if values.shape[1] != 3:
      raise ValueError(f"Unexpected RGB channel count in {name}")
    tensor.CopyFrom(numpy_helper.from_array(values[:, ::-1].copy(), name))
  scale.input[0] = gather.input[0]
  graph.initializer.remove(initializers[gather.input[1]])
  del graph.node[0]


def prepare(source: Path, destination: Path) -> None:
  model = onnx.load(source)
  if source.name == "speed_limit_us_value_classifier.onnx":
    # The live classifier also requests the original logits by OpenCV layer name.
    logits = next(n.output[0] for n in model.graph.node if n.name == "/model.10/linear/Gemm")
    inferred = onnx.shape_inference.infer_shapes(model)
    model.graph.output.append(next(v for v in inferred.graph.value_info if v.name == logits))

  model, valid = simplify(model)
  if not valid:
    raise ValueError(f"Could not simplify {source}")
  graph = model.graph
  identity = source.name == "traffic_sign_identity.onnx"
  if identity:
    prepare_identity(graph)
  constants = {i.name: numpy_helper.to_array(i) for i in graph.initializer}
  nodes = []
  for node in graph.node:
    attrs = {a.name: helper.get_attribute_value(a) for a in node.attribute}
    x = node.input[0]
    y = node.output[0]

    def scalar(suffix, value, node=node):
      name = node.name + suffix
      graph.initializer.append(numpy_helper.from_array(np.array([value], np.float32), name))
      return name

    def op(kind, suffix, inputs, output=None, node=node):
      name = node.name + suffix
      nodes.append(helper.make_node(kind, inputs, [output or name], name=name))
      return output or name

    if identity and node.op_type == "ReduceMean":
      if attrs.get("axes") != [2, 3] or attrs.get("keepdims", 1):
        raise ValueError(f"Unexpected identity pooling axes in {node.name}")
      # Use the v65 spatial pooling kernel across each feature map.
      pooled = op("GlobalAveragePool", "/pool", [x])
      nodes.append(helper.make_node("Flatten", [pooled], [y], name=node.name, axis=1))
    elif node.op_type == "HardSigmoid":
      scaled = op("Mul", "/scale", [x, scalar("/alpha", attrs.get("alpha", 0.2))])
      biased = op("Add", "/bias", [scaled, scalar("/beta", attrs.get("beta", 0.5))])
      op("Clip", "/clamp", [biased, scalar("/zero", 0), scalar("/one", 1)], y)
    elif node.op_type == "Softplus":
      # max(x, 0) + log(1 + exp(-abs(x))) avoids overflow for positive x.
      absolute = op("Abs", "/abs", [x])
      negative = op("Neg", "/neg", [absolute])
      exponent = op("Exp", "/exp", [negative])
      shifted = op("Add", "/onePlus", [exponent, scalar("/one", 1)])
      logarithm = op("Log", "/log", [shifted])
      positive = op("Relu", "/relu", [x])
      op("Add", "/result", [logarithm, positive], y)
    else:
      if node.op_type == "Split" and len(node.input) == 2:
        node.attribute.append(helper.make_attribute("split", constants[node.input[1]].tolist()))
        del node.input[1:]
      if node.op_type == "Reshape" and "allowzero" in attrs:
        if attrs["allowzero"]:
          raise ValueError(f"Unsupported literal zero in {node.name}")
        node.attribute.remove(next(a for a in node.attribute if a.name == "allowzero"))
      nodes.append(node)

  del graph.node[:]
  graph.node.extend(nodes)
  next(opset for opset in model.opset_import if not opset.domain).version = 11
  onnx.checker.check_model(model)
  onnx.save(model, destination)


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("source", type=Path)
  parser.add_argument("destination", type=Path)
  args = parser.parse_args()
  prepare(args.source, args.destination)
