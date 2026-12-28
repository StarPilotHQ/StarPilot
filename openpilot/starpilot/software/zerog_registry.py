"""Append one system-package safety mode without taking a replacement dispatcher."""
from pathlib import Path
import re

SCHEMA = "opendbc_repo/opendbc/car/car.capnp"
SAFETY = "opendbc_repo/opendbc/safety/"
TESTS = SAFETY + "tests/"


def files(mode):
  if type(mode) is not str or not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z][a-z0-9]*)*", mode) or len(mode) > 48:
    raise ValueError("Use a lowercase safety mode name with underscores")
  return SAFETY + f"modes/{mode}.h", TESTS + f"test_{mode}.py"


def validate(mode, paths, requires):
  tests = {p for p in paths if p.startswith(TESTS)}
  if mode is None:
    if tests:
      raise ValueError("A safety test needs a new safety mode")
    return
  header, test = files(mode)
  if tests != {test} or header not in paths or SCHEMA not in paths or SCHEMA not in requires or header in requires or test in requires:
    raise ValueError(f"Include {SCHEMA}, a new {header} and a new {test}. Keep the release modes and tests intact.")


def enum(schema):
  matches = re.findall(r"^  enum SafetyModel \{\n(.*?)^  \}", schema.decode(), re.M | re.S)
  if len(matches) != 1:
    raise ValueError("Unrecognized SafetyModel schema")
  return matches[0]


def identifier(mode):
  head, *parts = mode.split("_")
  return head + "".join(part.capitalize() for part in parts)


def number(mode, original, proposed):
  old = enum(original)
  new = enum(proposed)
  if mode is None:
    if old != new:
      raise ValueError("Keep SafetyModel intact or register a new mode with --safety-mode")
    return None
  files(mode)
  entries = re.findall(r"^    (\w+) @(\d+);", old, re.M)
  name = identifier(mode)
  if not entries or name in dict(entries):
    raise ValueError("Safety model name already in use or unknown schema")
  next_id = 1 + max(int(value) for _, value in entries)
  line = f"    {name} @{next_id};"
  if new != old + line + "\n" or next_id >= 65535:
    raise ValueError(f"Keep every existing SafetyModel ID. Append exactly {line.strip()}")
  return next_id


def register(root: Path, mode, model):
  """Generate the same three additions for the developer build and device build."""
  files(mode)
  symbol = "SAFETY_" + mode.upper()
  declaration = root / SAFETY / "declarations.h"
  registry = root / SAFETY / "safety.h"
  headers = declaration.read_text()
  code = registry.read_text()
  if re.search(rf"^#define (?:{symbol}\b|SAFETY_\w+ {model}U\b)", headers, re.M) or f"&{mode}_hooks" in code:
    raise ValueError("Panda safety mode or ID already registered")
  anchor = "\n#define GET_BIT("
  includes = "\nuint32_t GET_BYTES_LE("
  table = "  const safety_hook_config safety_hook_registry[] = {\n"
  if headers.count(anchor) != 1 or code.count(includes) != 1 or code.count(table) != 1:
    raise ValueError("Unrecognized Panda safety registry")
  headers = headers.replace(anchor, f"#define {symbol} {model}U\n" + anchor)
  code = code.replace(includes, f'#include "opendbc/safety/modes/{mode}.h"\n' + includes)
  code = code.replace(table, table + f"    {{{symbol}, &{mode}_hooks}},\n")
  declaration.write_text(headers)
  registry.write_text(code)
