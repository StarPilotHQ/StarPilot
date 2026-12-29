"""StarPilot's connection to networkd. networkd itself is in AGNOS, and tested in agnos-builder."""
import json
import socket
import sys
import threading

import pytest

from openpilot.starpilot.system.networkd_client import NetworkdClient, NetworkdError

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="macOS has no SOCK_SEQPACKET unix sockets")


class Server:
  """Answers each request with a state, and hangs up after ``answers`` of them"""
  def __init__(self, path, details=True, answers=100):
    self.details, self.answers, self.requests = details, answers, []
    self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    self.sock.bind(str(path))
    self.sock.listen()
    threading.Thread(target=self.serve, daemon=True).start()

  def serve(self):
    while True:
      client, _ = self.sock.accept()
      for seen in range(1, self.answers + 1):
        if not (data := client.recv(1 << 16)):
          break
        self.requests.append(json.loads(data))
        client.send(json.dumps({"seen": seen, "details": self.details}).encode())
      client.close()


def test_a_missing_or_old_networkd_is_reported(tmp_path):
  with pytest.raises(NetworkdError, match="not running"):
    NetworkdClient(tmp_path / "missing").state()
  Server(tmp_path / "old", details=False)
  with pytest.raises(NetworkdError, match="too old"):
    NetworkdClient(tmp_path / "old").state()


def test_a_request_is_sent_again_after_networkd_hung_up(tmp_path):
  server = Server(tmp_path / "socket", answers=2)
  client = NetworkdClient(tmp_path / "socket")
  assert client.request("hold", True)["seen"] == 2
  assert client.request("scan")["seen"] == 2
  assert server.requests == [["details"], ["hold", True], ["details"], ["scan"]]
