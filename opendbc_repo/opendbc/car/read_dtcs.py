from opendbc.car import uds
from opendbc.car.carlog import carlog
from opendbc.car.isotp_parallel_query import IsoTpParallelQuery

# UDS 0x19 ReadDTCInformation, 0x02 reportDTCByStatusMask, any status. Read only: nothing is cleared or changed.
READ_DTC_REQUEST = bytes([uds.SERVICE_TYPE.READ_DTC_INFORMATION, uds.DTC_REPORT_TYPE.DTC_BY_STATUS_MASK, 0xFF])
READ_DTC_RESPONSE = bytes([uds.SERVICE_TYPE.READ_DTC_INFORMATION + 0x40, uds.DTC_REPORT_TYPE.DTC_BY_STATUS_MASK])


def parse_dtcs(data: bytes) -> list[tuple[str, int]]:
  """(code, status) pairs from the response after its 59 02 header: a status mask, then 3 code bytes + status each."""
  records = data[1:]
  dtcs = []
  for i in range(0, len(records) - 3, 4):
    code, status = records[i:i + 3], records[i + 3]
    if any(code):  # some ECUs pad the last frame with zeros
      dtcs.append((f"{'PCBU'[code[0] >> 6]}{code[0] & 0x3F:02X}{code[1]:02X}-{code[2]:02X}", status))
  return dtcs


def log_dtcs(can_recv, can_send, bus: int, addrs: tuple[int, ...], timeout: float = 0.1, total_timeout: float = 1.0) -> dict[int, list[tuple[str, int]]]:
  """Read each ECU's stored DTCs once and log them, for diagnosis only. Never raises and never delays startup by more
  than about total_timeout: an ECU that does not answer is logged as such and left out of the result."""
  found: dict[int, list[tuple[str, int]]] = {}
  try:
    query = IsoTpParallelQuery(can_send, can_recv, bus, list(addrs), [READ_DTC_REQUEST], [READ_DTC_RESPONSE],
                               response_pending_timeout=total_timeout)
    for (addr, _), data in query.get_data(timeout, total_timeout=total_timeout).items():
      found[addr] = parse_dtcs(data)
  except Exception:
    carlog.exception("stored DTC read failed")
  for addr in addrs:
    if addr in found:
      codes = ", ".join(f"{code} (status {status:02x})" for code, status in found[addr]) or "none"
      carlog.warning(f"stored DTCs {hex(addr)} on bus {bus}: {codes}")
    else:
      carlog.warning(f"stored DTCs {hex(addr)} on bus {bus}: no answer")
  return found
