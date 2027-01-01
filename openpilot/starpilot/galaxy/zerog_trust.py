"""Maintain the packages that appear automatically in ZeroG.

Inspect a source, review the exact commit, and copy only approved packages into
the publisher's allowlist. Use sign to build the online snapshot. The build
command updates just the offline fallback. Native privileges remain in the release.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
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


def starter_index(source, index):
  """Supply the explicit decisions for previously approved, immutable starter releases."""
  from openpilot.starpilot.galaxy import zerog as zg
  if index.get("format") != 1 or "experimental" in index:
    return index
  declarations = {}
  for item in index["modules"]:
    if "experimental" not in item:
      pin = approval(dict(item, source=source["id"], manifest=zg.digest(zg.encode(item))))
      if pin and "experimental" in pin:
        declarations[item["id"]] = pin["experimental"]
  return dict(index, experimental=declarations) if declarations else index


def compile_catalog(entries, get, *, online=False):
  from openpilot.starpilot.galaxy import zerog as zg
  result = {}
  for row in entries:
    # Keep exact native approvals for installed ports, even after they leave Browse.
    row = dict(row, packages={k: v for k, v in row["packages"].items() if not v.get("retired")})
    if not row["packages"]:
      continue
    host, project, branch = zg.source_ref(row["host"], row["project"] + "@" + row["branch"])
    sid = key(host, project, branch)
    zg.require(branch and sid not in result and re.fullmatch(zg.REV, row["commit"]), "Duplicate source or invalid pin")
    source = dict(host=host, project=project, branch=branch, commit=row["commit"], id=sid)
    index = zg.decode(get(zg.raw_url(source, "zerog.json"), 256 * 1024))
    index = starter_index(source, index)
    selected = []
    level = 1
    for group in (index, *index.get("editions", [])):
      matches = [m for m in group["modules"] if m["id"] in row["packages"]]
      if matches:
        zg.parse_group(source, {"format": group["format"], "modules": matches}, index.get("experimental", {}))
        selected.extend(matches)
        level = max(level, group["format"])
    zg.require(len(selected) == len(row["packages"]) and {m["id"] for m in selected} == row["packages"].keys(), "Missing or duplicate package")
    declarations = {k: v for k, v in index.get("experimental", {}).items() if k in row["packages"]}
    index = {"name": index["name"], "format": level, "modules": selected}
    if declarations:
      index["experimental"] = declarations
    source = zg.read_catalog(source, index, get)
    for p in source["packages"]:
      pin = approval(dict(p, source=sid), entries)
      zg.require(pin, f'{project}/{p["id"]} has changed. Review the new version before publishing.')
      zg.require((p["kind"] == "Source") == bool(pin.get("native")), "Native sources need a separate build approval")
    if online:
      pictures = {p["id"]: p["pictures"] for p in source["packages"] if p["pictures"]}
      result[sid] = dict(host=host, project=project, branch=branch, commit=row["commit"], index=index, pictures=pictures)
    else:
      result[sid] = source
  return result


def signed_catalog(entries, get, private_key, revision):
  from openpilot.starpilot.galaxy import zerog as zg, zerog_store as store
  zg.require(type(entries) is list, "Expected a list of approved sources")
  sources = compile_catalog(entries, get, online=True)
  data = {"schema": 1, "revision": revision, "sources": list(sources.values())}
  data["signature"] = private_key.sign(zg.encode(data)).hex()
  raw = zg.encode(data) + b"\n"
  store.verify(raw)
  return raw


def main():
  from openpilot.starpilot.galaxy import zerog as zg
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("action", choices=["inspect", "build", "sign"])
  parser.add_argument("host", nargs="?", choices=["github", "gitlab"])
  parser.add_argument("source", nargs="?")
  parser.add_argument("--approvals", type=Path, help="Publisher's reviewed package list")
  parser.add_argument("--key", type=Path, help="Private Ed25519 signing key outside the checkout")
  parser.add_argument("--output", type=Path, help="Destination for the signed ZeroG catalog")
  args = parser.parse_args()
  deadline = time.monotonic() + 120

  def get(url, size):
    return zg.download(url, size, lambda: True, deadline)

  if args.action == "inspect":
    if not args.host or not args.source:
      parser.error("Specify a host and a username, owner/repo or owner/repo@branch")
    source = zg.resolve_source(*zg.public_ref(args.host, args.source, get), get)
    modules = zg.decode(get(zg.raw_url(source, "zerog.json"), 256 * 1024))["modules"]
    source.pop("id")
    source["packages"] = {m["id"]: {"version": m["version"], "sha256": zg.digest(zg.encode(m))} for m in modules}
    print(json.dumps(source, indent=2))
  elif args.action == "sign":
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if not (args.approvals and args.key and args.output):
      parser.error("Specify --approvals, --key and --output")
    mode = args.key.lstat().st_mode
    if not stat.S_ISREG(mode) or mode & 0o077 or args.output.resolve() in (args.key.resolve(), args.approvals.resolve()):
      parser.error("Use a private signing key and a separate output file")
    secret = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    raw = signed_catalog(json.loads(args.approvals.read_bytes()), get, secret, time.time_ns())
    args.output.write_bytes(raw)
    print(f"Verified signed ZeroG catalog ({len(raw)} bytes)")
  else:
    data = zg.encode(compile_catalog(pins(), get))
    zg.require(len(data) <= 3 * 1024 * 1024, "Starter catalog exceeds 3 MiB")
    DEFAULT.write_bytes(data + b"\n")


if __name__ == "__main__":
  main()
