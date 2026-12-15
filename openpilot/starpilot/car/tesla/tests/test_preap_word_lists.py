"""Every pre-AP safety word the host can start with is accepted by every layer that enumerates the words: the shared word
constants, the host AOL native acceptance (aol.py), its native C++ counterpart (aol_policy.h), pandad's pedal staging
(preap_pedal_wire.h) and the panda admission (tesla_preap.h). A word one layer refuses fails closed but leaves the car
unable to engage, so the lists must move together."""
import itertools
import re
from pathlib import Path

import pytest

from opendbc.car.tesla.preap.constants import (HOST_RADAR_CONFIG, NO_PEDAL_ACC_WORDS, PEDAL_WORDS, RADAR_STOCK_WORDS,
                                               RADAR_WORDS, STOCK_WORDS)
from openpilot.starpilot.car.tesla.aol import PREAP_WORDS, native_profile_supported
from openpilot.starpilot.car.tesla.radar_settings import DONOR_TYPES, EPAS_TYPES, RadarSettings, radar_word

ROOT = Path(__file__).resolve().parents[5]
TESLA_PREAP = 39


def _words(path, start, end, pattern):
  text = (ROOT / path).read_text()
  i = text.index(start)
  return {int(w) for w in re.findall(pattern, text[i:text.index(end, i)])}


def produced_words():
  words = {0, 1}  # no radar: stock and pedal
  for donor, epas, vin, read in itertools.product(DONOR_TYPES, EPAS_TYPES, ("", "5YJSA1H1XEFP00000"), (False, True)):
    settings = RadarSettings(enabled=True, behind_nosecone=False, offset=0.0, valid=True, donor_type=donor, epas_type=epas,
                             donor_vin=vin, read_requested=read)
    word = radar_word(settings)
    words |= {word, word | 1}
  return words


def test_constants_partition_the_admitted_words():
  # Upstream's no-pedal ACC (bit 8) is a third family beside stock and pedal: 8 without radar, 10 and 14 with it.
  families = (set(STOCK_WORDS), set(PEDAL_WORDS), set(NO_PEDAL_ACC_WORDS))
  assert set(PREAP_WORDS) == set().union(*families) and len(PREAP_WORDS) == sum(map(len, families))
  assert all(not a & b for a, b in itertools.combinations(families, 2))
  assert set(RADAR_STOCK_WORDS) <= set(STOCK_WORDS) and set(RADAR_WORDS) == {w for w in PREAP_WORDS if w & 2}
  # No-pedal ACC owns bit 8; the host radar config moved to bit 16 and is never combined with it.
  assert all(w & 8 and not w & (1 | HOST_RADAR_CONFIG) for w in NO_PEDAL_ACC_WORDS)
  assert all(not w & 8 for w in STOCK_WORDS + PEDAL_WORDS)


def test_every_produced_word_is_admitted_everywhere():
  produced = produced_words()
  # The host radar config path is reachable. It is bit 16 (words 18 and 19) since upstream's no-pedal ACC took bit 8.
  assert {2 | HOST_RADAR_CONFIG, 3 | HOST_RADAR_CONFIG} == {18, 19} <= produced
  assert not produced & set(NO_PEDAL_ACC_WORDS)  # the radar settings never select no-pedal ACC
  assert produced <= set(PREAP_WORDS)
  assert all(native_profile_supported(TESLA_PREAP, w) for w in produced)


@pytest.mark.parametrize("path,start,end,pattern,expected", [
  ("openpilot/starpilot/car/tesla/aol_policy.h", "tesla_preap_aol_param", "}", r"param == (\d+)U", PREAP_WORDS),
  ("openpilot/selfdrive/pandad/preap_pedal_wire.h", "> preap_pedal_words(", "uint32_t segments", r"word != (\d+)", PEDAL_WORDS),
  ("openpilot/selfdrive/pandad/preap_pedal_wire.h", "bool preap_no_pedal_startup(", "\n}", r"word == (\d+)", NO_PEDAL_ACC_WORDS),
  ("opendbc_repo/opendbc/safety/modes/tesla_preap.h", "const bool pedal_word =", ";", r"param == (\d+)U", PEDAL_WORDS),
  ("opendbc_repo/opendbc/safety/modes/tesla_preap.h", "tesla_preap_admitted = (", ") || pedal", r"param == (\d+)U", STOCK_WORDS),
  ("opendbc_repo/opendbc/safety/modes/tesla_preap.h", "bool tesla_preap_no_pedal_param(", "\n}", r"param == (\d+)U",
   NO_PEDAL_ACC_WORDS),
  ("opendbc_repo/opendbc/safety/safety.h", "const bool preap_pedal_ready =", "&&\n", r"param == (\d+)U", PEDAL_WORDS),
])
def test_native_word_lists_match_the_constants(path, start, end, pattern, expected):
  assert _words(path, start, end, pattern) == set(expected)


def test_native_acceptance_refuses_other_words():
  assert [w for w in range(1 << 16) if native_profile_supported(TESLA_PREAP, w)] == sorted(PREAP_WORDS)
