from openpilot.cereal import messaging
from openpilot.selfdrive.pandad import can_capnp_to_list, can_list_to_can_capnp


def test_optional_receipt_filter_preserves_physical_frames_and_batch_stamps():
  frames = [(0x340, b'physical', 0), (0x340, b'returned', 128),
            (0x421, b'physical', 2), (0x421, b'rejected', 194)]
  receipts = [frames[1], frames[3]]
  packets = [can_list_to_can_capnp(batch) for batch in (frames, receipts, [])]
  stamps = [int(messaging.log_from_bytes(packet).logMonoTime) for packet in packets]

  assert can_capnp_to_list(packets) == list(zip(stamps, (frames, receipts, []), strict=True))
  assert can_capnp_to_list(packets, include_tx_receipts=False) == list(zip(stamps, ([frames[0], frames[2]], [], []), strict=True))
