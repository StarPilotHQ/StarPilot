"""Split the sign detector's spatial heads from its coordinate and score decoding."""

import argparse
from pathlib import Path

import onnx


def split_detector(source: Path, heads: Path, decoder: Path, features: bool = False) -> None:
  model = onnx.shape_inference.infer_shapes(onnx.load(source))
  shapes = {v.name: v.type.tensor_type.shape.dim for v in model.graph.value_info}
  spatial = []
  for node in model.graph.node:
    if node.op_type != "Reshape" or not node.name.startswith(("/model.23/Reshape", "stop//head/detect/Reshape", "tiny/scores")):
      continue
    dims = shapes[node.input[0]]
    if len(dims) != 4 or dims[1].dim_value not in (1, 4):
      raise ValueError(f"Unexpected sign head shape for {node.name}")
    spatial.append(node.input[0])

  if features:
    # End at each head's last feature map; the CPU decoder runs the final convolutions in float.
    producers = {output: node for node in model.graph.node for output in node.output}
    def feature(tensor):
      node = producers[tensor]
      if node.op_type == "Sigmoid":
        node = producers[node.input[0]]
      if node.op_type != "Conv":
        raise ValueError(f"Unexpected sign head producer for {tensor}")
      return node.input[0]
    spatial = [feature(tensor) for tensor in spatial]

  outputs = [v.name for v in model.graph.output]
  expected = 2 if outputs == ["stop/output0"] else 9
  if len(spatial) != expected:
    raise ValueError(f"Expected {expected} spatial heads, found {len(spatial)}")
  extractor = onnx.utils.Extractor(model)
  head_graph = extractor.extract_model(["images"], spatial)
  # The STOP rejection branch also consumes the preprocessed image.
  decode_graph = extractor.extract_model([*spatial, "images"], outputs)
  for graph, path in ((head_graph, heads), (decode_graph, decoder)):
    onnx.checker.check_model(graph)
    onnx.save(graph, path)


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__)
  for argument in ("source", "heads", "decoder"):
    parser.add_argument(argument, type=Path)
  parser.add_argument("--features", action="store_true", help="emit the last feature maps instead of the head outputs")
  args = parser.parse_args()
  split_detector(args.source, args.heads, args.decoder, args.features)
