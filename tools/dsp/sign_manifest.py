"""Pin the prepared sign graphs, decoder and converted DLCs for a replay run."""

import argparse
import hashlib
import json
from pathlib import Path

import onnx


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("directory", type=Path, help="directory containing the DLCs and split decoder")
  parser.add_argument("graphs", type=Path, help="directory containing the prepared ONNX graphs")
  parser.add_argument("detector", help="joint detector heads DLC filename")
  parser.add_argument("classifier", help="numeric value classifier DLC filename")
  parser.add_argument("identity", help="identity verifier DLC filename")
  args = parser.parse_args()
  directory = args.directory
  manifest = {}
  for key, graph, dlc in (("detector", "traffic_signs_us_detector-heads", args.detector),
                          ("classifier", "speed_limit_us_value_classifier", args.classifier),
                          ("identity", "traffic_sign_identity", args.identity)):
    model = onnx.load(args.graphs / f"{graph}.onnx").graph
    def shape(value):
      return [d.dim_value for d in value.type.tensor_type.shape.dim]
    manifest[key] = {"dlc": dlc, "digest": hashlib.sha256((directory / dlc).read_bytes()).hexdigest(),
                     "image": shape(model.input[0]), "outputs": {v.name: shape(v) for v in model.output}}
  decoder = "traffic_signs_us_detector-decoder.onnx"
  manifest["decoder"] = {"file": decoder, "digest": hashlib.sha256((directory / decoder).read_bytes()).hexdigest()}
  with (directory / "sign-manifest.json").open("x") as stream:
    json.dump(manifest, stream, indent=2)


if __name__ == "__main__":
  main()
