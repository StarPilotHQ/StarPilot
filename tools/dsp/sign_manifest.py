"""Pin the sign DLCs and their float CPU decoders for the driving sign reader."""

import argparse
import hashlib
import json
from pathlib import Path

import onnx


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("directory", type=Path, help="directory containing the DLCs and split decoders")
  parser.add_argument("graphs", type=Path, help="directory containing the split feature graphs (split_sign_detector.py --features)")
  args = parser.parse_args()
  directory = args.directory

  def shape(value):
    return [d.dim_value for d in value.type.tensor_type.shape.dim]

  def entry(dlc, graph):
    model = onnx.load(graph).graph
    return {"dlc": dlc, "digest": hashlib.sha256((directory / dlc).read_bytes()).hexdigest(),
            "image": shape(model.input[0]), "outputs": {v.name: shape(v) for v in model.output}}

  def decoder(name):
    return {"file": name, "digest": hashlib.sha256((directory / name).read_bytes()).hexdigest()}

  manifest = {
    "detector": entry("traffic_signs_us_detector-feat.dlc", args.graphs / "traffic_signs_us_detector-feat.onnx"),
    "decoder": decoder("traffic_signs_us_detector-featdecoder.onnx"),
    "stop_detector": entry("traffic_signs_us_stop_detector-feat.dlc", args.graphs / "traffic_signs_us_stop_detector-feat.onnx"),
    "stop_decoder": decoder("traffic_signs_us_stop_detector-featdecoder.onnx"),
  }
  with (directory / "manifest.json").open("w") as stream:
    stream.write(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
  main()
