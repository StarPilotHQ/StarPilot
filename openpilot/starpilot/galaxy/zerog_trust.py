"""Maintain the packages that appear automatically in ZeroG.

Run `python3 -m openpilot.starpilot.galaxy.zerog_trust inspect github owner/main`.
Review the files at that commit. Copy only the approved package entries and
source details into trusted_packages.json. A port also needs the qualified
opendbc tree, platform IDs and expected dashcam mode under its native key.
Run `python3 -m openpilot.starpilot.galaxy.zerog_trust build` and ship both
JSON files together. Inspecting a repo never approves it.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time

LIST = "openpilot/starpilot/galaxy/trusted_packages.json"
TRUSTED = Path(__file__).with_name("trusted_packages.json")
DEFAULT = TRUSTED.with_name("zerog_default.json")


def key(host, project, branch):
  return hashlib.sha256(json.dumps([host, project, branch], separators=(",", ":")).encode()).hexdigest()[:20]


def pins():
  return json.loads(TRUSTED.read_bytes())


def approval(item, entries=None):
  for row in pins() if entries is None else entries:
    if key(row["host"], row["project"], row["branch"]) != item["source"]:
      continue
    pin = row["packages"].get(item["id"])
    if pin and pin["version"] == item["version"] and pin["sha256"] == item.get("manifest"):
      return pin
  return None


def compile_catalog(entries, get):
  from openpilot.starpilot.galaxy import zerog as zg
  result = {}
  for row in entries:
    host, project, branch = zg.source_ref(row["host"], row["project"] + "@" + row["branch"])
    sid = key(host, project, branch)
    zg.require(branch and sid not in result and re.fullmatch(zg.REV, row["commit"]), "Duplicate source or invalid pin")
    source = {**row, "id": sid}
    index = zg.decode(get(zg.raw_url(source, "zerog.json"), 256 * 1024))
    selected = [m for m in index["modules"] if m["id"] in row["packages"]]
    zg.require(len(selected) == len(row["packages"]) and {m["id"] for m in selected} == row["packages"].keys(), "Missing or duplicate package")
    source = zg.read_catalog(source, {**index, "modules": selected}, get)
    for p in source["packages"]:
      pin = approval(dict(p, source=sid), entries)
      zg.require(pin, f'{project}/{p["id"]} has changed. Review the new version before publishing.')
      zg.require((p["kind"] == "Source") == bool(pin.get("native")), "Native sources need a separate build approval")
    result[sid] = source
  return result


def main():
  from openpilot.starpilot.galaxy import zerog as zg
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("action", choices=["inspect", "build"])
  parser.add_argument("host", nargs="?", choices=["github", "gitlab"])
  parser.add_argument("source", nargs="?")
  args = parser.parse_args()
  deadline = time.monotonic() + 120

  def get(url, size):
    return zg.download(url, size, lambda: True, deadline)

  if args.action == "inspect":
    if not args.host or not args.source:
      parser.error("Specify a host and username/branch or owner/repo@branch")
    source = zg.resolve_source(*zg.source_ref(args.host, args.source), get)
    modules = zg.decode(get(zg.raw_url(source, "zerog.json"), 256 * 1024))["modules"]
    source.pop("id")
    source["packages"] = {m["id"]: {"version": m["version"], "sha256": zg.digest(zg.encode(m))} for m in modules}
    print(json.dumps(source, indent=2))
  else:
    data = zg.encode(compile_catalog(pins(), get))
    zg.require(len(data) <= 3 * 1024 * 1024, "Starter catalog exceeds 3 MiB")
    DEFAULT.write_bytes(data + b"\n")


if __name__ == "__main__":
  main()
