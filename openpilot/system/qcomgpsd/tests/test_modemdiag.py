from unittest.mock import Mock, patch

from openpilot.system.qcomgpsd.modemdiag import DIAG_LOG_F, ModemDiag, send_recv


def test_request_discards_old_kernel_and_python_bytes_before_sending():
  diag = ModemDiag.__new__(ModemDiag)
  packet_type = 115
  diag.pend = diag.hdlc_encapsulate(bytes([packet_type]) + b"old parsed reply")
  buffer = bytearray(diag.hdlc_encapsulate(bytes([packet_type]) + b"old serial reply"))
  diag.serial = Mock(fd=5)
  diag.serial.reset_input_buffer.side_effect = buffer.clear
  diag.serial.read.side_effect = lambda _: bytes(buffer)

  def reply(request):
    assert request == diag.hdlc_encapsulate(bytes([packet_type]) + b"request")
    buffer.extend(diag.hdlc_encapsulate(bytes([DIAG_LOG_F]) + b"async"))
    buffer.extend(diag.hdlc_encapsulate(bytes([packet_type]) + b"new reply"))

  diag.serial.write.side_effect = reply
  with patch("openpilot.system.qcomgpsd.modemdiag.select.select") as select:
    assert send_recv(diag, packet_type, b"request") == (packet_type, b"new reply")
    select.assert_called_once_with([5], [], [])
  diag.serial.reset_input_buffer.assert_called_once()
  assert not diag.pend


def test_receive_timeout_preserves_partial_modem_frame():
  diag = ModemDiag.__new__(ModemDiag)
  diag.pend = b''
  raw = diag.hdlc_encapsulate(bytes([DIAG_LOG_F]) + b'position report')
  diag.serial = Mock(fd=5)
  diag.serial.read.side_effect = (raw[:5], raw[5:])
  with patch("openpilot.system.qcomgpsd.modemdiag.select.select",
             side_effect=[([5], [], []), ([], [], []), ([5], [], [])]):
    assert diag.recv(timeout=.1) is None
    assert diag.pend == raw[:5]
    assert diag.recv(timeout=.1) == (DIAG_LOG_F, b'position report')
    assert len(diag.pend) == 0
