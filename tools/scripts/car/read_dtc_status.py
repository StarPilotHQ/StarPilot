#!/usr/bin/env python3
import argparse
import sys
from subprocess import check_output, CalledProcessError
from opendbc.car.carlog import carlog
from opendbc.car.uds import (DTC_REPORT_TYPE, DTC_STATUS_MASK_TYPE, SESSION_TYPE, MessageTimeoutError, NegativeResponseError,
                              UdsClient, get_dtc_num_as_str, get_dtc_status_names)
from opendbc.car.structs import CarParams
from panda import Panda

parser = argparse.ArgumentParser(description="read DTC status")
target = parser.add_mutually_exclusive_group(required=True)
target.add_argument("addr", type=lambda x: int(x, 0), nargs="?")
target.add_argument("--vw-mqb-radar", action="store_true", help="read the VW MQB front radar in its current diagnostic session")
parser.add_argument("--snapshots", action="store_true", help="also read stored freeze frames for the returned fault codes")
parser.add_argument("--bus", type=int, default=0)
parser.add_argument('--debug', action='store_true')
args = parser.parse_args()

if args.debug:
  carlog.setLevel('DEBUG')

try:
  check_output(["pidof", "pandad"])
  print("pandad is running, please kill openpilot before running this script! (aborted)")
  sys.exit(1)
except CalledProcessError as e:
  if e.returncode != 1: # 1 == no process found (pandad not running)
    raise e

if args.vw_mqb_radar:
  from opendbc.car.volkswagen.values import VOLKSWAGEN_RX_OFFSET
  addr = 0x757
  response_addr = addr + VOLKSWAGEN_RX_OFFSET
else:
  addr, response_addr = args.addr, None

panda = Panda()
panda.set_safety_mode(CarParams.SafetyModel.elm327)
uds_client = UdsClient(panda, addr, rx_addr=response_addr, bus=args.bus)
if not args.vw_mqb_radar:
  print("extended diagnostic session ...")
  uds_client.diagnostic_session_control(SESSION_TYPE.EXTENDED_DIAGNOSTIC)
print("read diagnostic codes ...")
data = uds_client.read_dtc_information(DTC_REPORT_TYPE.DTC_BY_STATUS_MASK, DTC_STATUS_MASK_TYPE.ALL)
if not data or (len(data) - 1) % 4:
  sys.exit("Invalid DTC status response")
print("status availability:", " ".join(get_dtc_status_names(data[0])))
print("DTC status:")
for i in range(1, len(data), 4):
  code = data[i:i+3]
  if code == bytes(3):
    continue
  dtc_num = get_dtc_num_as_str(code)
  dtc_status = " ".join(get_dtc_status_names(data[i+3]))
  print(dtc_num, dtc_status)
  if args.snapshots:
    try:
      record = uds_client.read_dtc_information(DTC_REPORT_TYPE.DTC_SNAPSHOT_RECORD_BY_DTC_NUMBER, dtc_mask_record=int.from_bytes(code, "big"))
    except (NegativeResponseError, MessageTimeoutError) as e:
      print("Snapshot unavailable", e)
      continue
    if len(record) < 4 or record[:3] != code or len(record) == 5:
      sys.exit("Invalid DTC snapshot response")
    print("Snapshot", record.hex() if len(record) > 4 else "not stored")
