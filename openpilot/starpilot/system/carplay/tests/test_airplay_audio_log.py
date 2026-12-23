import plistlib

from openpilot.starpilot.system.carplay.airplay.session import describe, rtp_summary


def test_describe_hides_key_material_and_keeps_the_audio_details():
  stream = {"type": 100, "audioType": "speechRecognition", "audioFormat": 0x400, "shk": b"\x01" * 32,
            "streamConnectionID": 42, "nested": {"key": b"\x02" * 16, "values": [1, 2]}}
  shown = describe(plistlib.loads(plistlib.dumps(stream)))
  assert shown["shk"] == "<32 bytes>" and shown["nested"]["key"] == "<16 bytes>"
  assert shown["audioType"] == "speechRecognition" and shown["audioFormat"] == "1024" and shown["nested"]["values"] == ["1", "2"]
  assert "\\x01" not in str(shown)


def test_rtp_summary_reads_the_header():
  packet = bytes([0x80, 0xE0, 0x00, 0x07]) + bytes(8) + b"payload"
  assert rtp_summary(packet) == "19 bytes v2 pt=96 marker=1 seq=7"
  assert rtp_summary(b"\x80") == "1 bytes (short)"
