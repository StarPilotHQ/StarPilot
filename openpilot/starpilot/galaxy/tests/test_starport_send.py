"""Send StarPort Logs: the Discord upload, its per-device thread cache, the background job and its routes."""

import http.client
import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from openpilot.starpilot.galaxy import starport_send
from openpilot.starpilot.system.starport import bluetooth_state
from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
from openpilot.starpilot.galaxy.server import make_server
from openpilot.starpilot.galaxy.starport_send import (DISCORD_FILE_LIMIT, MESSAGE_LIMIT, SendBusy, SendRejected, StarPortLogSender,
                                                      clean_discord, clean_message, send, thread_title)

URL = "https://discord.example/api/webhooks/1/token"
SUMMARY = {"device_id": "0123456789abcdef", "car_fingerprint": "HONDA_CIVIC_2022", "head_unit": "Honda Display Audio",
           "branch": "Dom", "commit": "abcdef1234567890"}


class WithSummaryTest(unittest.TestCase):
  def test_adds_summary_to_bundle(self):
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
      archive.writestr("REPORT.txt", "report")
    seen = []

    def bundle(**kwargs):
      seen.append(kwargs)
      return "logs.zip", source.getvalue()
    name, data = starport_send.with_summary(bundle, lambda: {**SUMMARY, "setup": "adapter", "repo": "starpilothq/openpilot",
                                                                          "current_setup": "wireless / builtin", "paired": "no"})(system_snapshot=False)
    self.assertEqual((name, seen), ("logs.zip", [{"system_snapshot": False}]))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
      self.assertEqual(archive.read("REPORT.txt"), b"report")
      text = archive.read("SUMMARY.txt").decode()
    for line in ("Car: HONDA_CIVIC_2022", "Head unit: Honda Display Audio", "Current setup: wireless / builtin", "Paired: no",
                 "Last session: unknown · adapter", "Branch Dom @ abcdef1234"):
      self.assertIn(line, text)



class SetupLinesTest(unittest.TestCase):
  CAR = "C4:B7:57:6E:AC:E2"

  def test_paired_line_for_each_case(self):
    found = {"/org/bluez/hci0/dev_1": {"org.bluez.Device1": {"Address": self.CAR, "Paired": True, "Bonded": False}}}
    with mock.patch.object(bluetooth_state, "objects", return_value=found):
      self.assertTrue(starport_send._paired({"connection": "wireless", "car_type": "builtin"}).startswith("no - pair the car"))
      self.assertTrue(starport_send._paired({"connection": "wireless", "car_type": "adapter", "receiver_address": "AA:AA:AA:AA:AA:AA"})
                      .startswith("no - the chosen adapter is no longer paired"))
      self.assertEqual(starport_send._paired({"connection": "wireless", "receiver_address": self.CAR}), "yes (car) · bonded no · connected no")
    self.assertEqual(starport_send._paired({"connection": "wired"}), "not needed for wired")

  def test_current_setup(self):
    self.assertEqual(starport_send._current_setup({"connection": "wireless", "car_type": "", "car_profile_override": "kia"}),
                     "wireless / auto / profile kia")
    self.assertEqual(starport_send._current_setup({"connection": "wired", "car_type": "builtin"}), "wired")

  def test_last_session(self):
    with tempfile.TemporaryDirectory() as directory:
      logs = Path(directory)
      self.assertEqual(starport_send._last_session(logs), "none yet")
      (logs / "session-000001-20261209-231433.jsonl").write_text(
        json.dumps({"event": "session_start", "t": "2026-12-09T23:14:33+00:00", "setup": {"type": "usb"}}) + "\n")
      self.assertEqual(starport_send._last_session(logs), "2026-12-09 23:14")
      (logs / "session-000002-20261210-010000.jsonl").write_text("not json\n")
      self.assertEqual(starport_send._last_session(logs), "date unknown")


class Response:
  def __init__(self, status_code=200, body=None):
    self.status_code, self.body = status_code, body if body is not None else {"channel_id": "555"}

  def json(self):
    return self.body


class Poster:
  def __init__(self, *responses):
    self.responses, self.calls = list(responses), []

  def __call__(self, url, data, files, timeout):
    self.calls.append({"url": url, "payload": json.loads(data["payload_json"]), "files": files})
    return self.responses.pop(0)


def query(call):
  return {key: values[0] for key, values in parse_qs(urlsplit(call["url"]).query).items()}


class SendTest(unittest.TestCase):
  def setUp(self):
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.threads = Path(temporary.name)

  def send(self, post, note="Dropped at the light", data=b"zip"):
    return send(data, "logs.zip", note, SUMMARY, url=URL, post=post, thread_dir=self.threads)

  def test_first_send_opens_a_device_thread_and_later_sends_reuse_it(self):
    first = Poster(Response(body={"channel_id": "555"}))
    self.assertIsNone(self.send(first))
    call = first.calls[0]
    self.assertEqual(call["payload"]["thread_name"], thread_title(SUMMARY))
    self.assertTrue(call["payload"]["thread_name"].startswith("HONDA_CIVIC_2022 "))
    self.assertEqual(call["payload"]["allowed_mentions"], {"parse": []})
    self.assertIn("Note: Dropped at the light", call["payload"]["content"])
    self.assertIn("Head unit: Honda Display Audio", call["payload"]["content"])
    self.assertIn("Last session: unknown · setup unknown", call["payload"]["content"])  # no session log recorded a setup in this fixture
    self.assertIn("Handshake: unknown", call["payload"]["content"])
    self.assertNotIn(SUMMARY["device_id"], call["payload"]["content"])
    self.assertEqual(query(call), {"wait": "true"})
    self.assertEqual(call["files"]["files[0]"], ("logs.zip", b"zip", "application/zip"))
    self.assertNotIn("token", "".join(path.read_text() for path in self.threads.iterdir()))

    second = Poster(Response())
    self.assertIsNone(self.send(second))
    self.assertEqual(query(second.calls[0])["thread_id"], "555")
    self.assertNotIn("thread_name", second.calls[0]["payload"])

  def test_deleted_thread_is_forgotten_and_a_new_one_opened(self):
    self.send(Poster(Response(body={"channel_id": "555"})))
    poster = Poster(Response(404, {"code": 10003}), Response(body={"channel_id": "777"}))
    self.assertIsNone(self.send(poster))
    self.assertEqual(query(poster.calls[0])["thread_id"], "555")
    self.assertNotIn("thread_id", query(poster.calls[1]))
    self.assertEqual(poster.calls[1]["payload"]["thread_name"], thread_title(SUMMARY))
    third = Poster(Response())
    self.send(third)
    self.assertEqual(query(third.calls[0])["thread_id"], "777")

  def test_refusals_and_oversize_raise_without_posting(self):
    with self.assertRaisesRegex(SendRejected, "HTTP 401: Invalid Webhook Token"):
      self.send(Poster(Response(401, {"message": "Invalid Webhook Token"})))
    poster = Poster()
    with self.assertRaisesRegex(SendRejected, "10 MB"):
      self.send(poster, data=b"x" * (DISCORD_FILE_LIMIT + 1))
    self.assertEqual(poster.calls, [])
    with self.assertRaisesRegex(SendRejected, "isn't set up"):
      send(b"zip", "logs.zip", "", SUMMARY, url="", post=poster, thread_dir=self.threads)

  def test_message_is_limited_and_single_line(self):
    self.assertEqual(MESSAGE_LIMIT, 60)
    self.assertEqual(clean_message("  car\nwent black  "), "car went black")
    self.assertEqual(clean_message("x" * 60), "x" * 60)
    for bad in ("x" * 61, "", "  \n ", None, 5):
      with self.assertRaises(SendRejected):
        clean_message(bad)

  def test_built_in_webhook_and_override(self):
    self.assertTrue(starport_send.webhook_url(self.threads / "absent").startswith("https://discord.com/api/webhooks/"))
    override = self.threads / "webhook_url"
    override.write_text(f"{URL}\n")
    self.assertEqual(starport_send.webhook_url(override), URL)
    override.write_text("")
    self.assertEqual(starport_send.webhook_url(override), starport_send.webhook_url(self.threads / "absent"))


class SenderJobTest(unittest.TestCase):
  def wait(self, job):
    deadline = time.monotonic() + 2
    while job.status()["state"] == "sending" and time.monotonic() < deadline:
      time.sleep(0.01)
    return job.status()

  def test_sends_in_the_background_and_drops_the_snapshot_when_too_big(self):
    bundles, sent = [], []
    sending, release = threading.Event(), threading.Event()

    def bundle(system_snapshot=True):
      bundles.append(system_snapshot)
      return "logs.zip", b"x" * (DISCORD_FILE_LIMIT + 1 if system_snapshot else 10)

    def sender(*args, **kwargs):
      sending.set()
      if not release.wait(2):
        raise TimeoutError("The test did not release the send")
      sent.append((args, kwargs))

    job = StarPortLogSender(bundle, sender=sender, summary=lambda: SUMMARY, url=lambda: URL, official=lambda: True)
    try:
      self.assertEqual(job.start("hello")["state"], "sending")
      self.assertTrue(sending.wait(2))
      self.assertEqual(job.status()["state"], "sending")
      self.assertEqual(sent, [])
    finally:
      release.set()
      if job._thread is not None:
        job._thread.join(2)
        self.assertFalse(job._thread.is_alive())
    status = self.wait(job)
    self.assertEqual(status["state"], "sent")
    self.assertIn("snapshot was left out", status["message"])
    self.assertEqual(bundles, [True, False])
    self.assertEqual(sent, [((b"x" * 10, "logs.zip", "hello", SUMMARY), {"discord": ""})])

  def test_one_send_at_a_time_and_failures_are_reported(self):
    release = threading.Event()

    def sender(*_, **__):
      release.wait(2)
      raise SendRejected("Discord refused the logs (HTTP 500).")

    job = StarPortLogSender(lambda **_: ("logs.zip", b"zip"), sender=sender, summary=lambda: SUMMARY, url=lambda: URL, official=lambda: True)
    job.start("first")
    with self.assertRaises(SendBusy):
      job.start("again")
    release.set()
    self.assertEqual(self.wait(job), {"state": "failed", "message": "Discord refused the logs (HTTP 500).", "available": True,
                                      "fork": False, "messageLimit": 60})


class SendHTTPTest(unittest.TestCase):
  def setUp(self):
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.owner = GalaxyAccessOwner(Path(temporary.name) / "access")
    self.job = mock.Mock()
    self.job.status.return_value = {"state": "idle", "message": "", "available": True, "messageLimit": 60}
    self.job.start.return_value = {"state": "sending", "message": "Collecting logs", "available": True, "messageLimit": 60}
    self.server = make_server(port=0, owner=self.owner, starport_log_sender=self.job)
    self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    self.thread.start()
    self.addCleanup(self.close_server)
    self.assertTrue(self.owner.configure("password123", lambda: True))

  def close_server(self):
    self.server.shutdown()
    self.thread.join(timeout=2)
    self.server.server_close()

  def request(self, path, *, method="GET", body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
    try:
      origin = {"Origin": f"http://127.0.0.1:{self.server.server_port}"} if method == "POST" else {}
      connection.request(method, path, body=body, headers={"Forwarded": "for=203.0.113.8", **origin, **(headers or {})})
      response = connection.getresponse()
      return response.status, response.read(), dict(response.getheaders())
    finally:
      connection.close()

  def post(self, body, cookie=None):
    headers = {"Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
    return self.request("/api/starport/logs/send", method="POST", body=json.dumps(body), headers=headers)

  def login(self):
    status, _, headers = self.post_login()
    self.assertEqual(status, 200)
    return headers["Set-Cookie"].split(";", 1)[0]

  def post_login(self):
    return self.request("/api/auth/login", method="POST", body=json.dumps({"password": "password123"}),
                        headers={"Content-Type": "application/json"})

  def test_requires_a_session(self):
    self.assertEqual(self.request("/api/starport/logs/send")[0], 401)
    self.assertEqual(self.post({"message": "hi"})[0], 401)
    self.job.start.assert_not_called()

  def test_status_start_and_rejections(self):
    cookie = self.login()
    status, body, _ = self.request("/api/starport/logs/send", headers={"Cookie": cookie})
    self.assertEqual((status, json.loads(body)["state"]), (200, "idle"))

    status, body, _ = self.post({"message": "Black screen after unlock"}, cookie)
    self.assertEqual((status, json.loads(body)["state"]), (202, "sending"))
    self.job.start.assert_called_once_with("Black screen after unlock", "")
    self.assertEqual(self.post({"message": "hi", "discord": "starfan_42"}, cookie)[0], 202)
    self.job.start.assert_called_with("hi", "starfan_42")

    self.assertEqual(self.post({"message": "hi", "extra": 1}, cookie)[0], 400)
    self.job.start.side_effect = SendRejected("Keep the message to 60 characters.")
    self.assertEqual(self.post({"message": "x" * 61}, cookie)[0], 400)
    self.job.start.side_effect = SendBusy("StarPort logs are already being sent.")
    self.assertEqual(self.post({"message": "hi"}, cookie)[0], 409)



class DiscordFollowUpTest(unittest.TestCase):
  def test_a_handle_is_optional_and_checked(self):
    self.assertEqual(clean_discord(""), "")
    self.assertEqual(clean_discord("  @star.fan_42 "), "star.fan_42")
    self.assertEqual(clean_discord("OldName#1234"), "OldName#1234")
    for bad in ("x", "has space", "<@123>", "a" * 33, 5):
      with self.assertRaises(SendRejected):
        clean_discord(bad)

  def test_the_post_shows_the_handle_in_code_and_never_pings(self):
    with tempfile.TemporaryDirectory() as directory:
      post = Poster(Response())
      send(b"zip", "logs.zip", "Black screen", SUMMARY, url=URL, post=post, thread_dir=Path(directory), discord="star.fan_42")
      payload = post.calls[0]["payload"]
      self.assertIn("Follow-up: Discord `star.fan_42`", payload["content"])
      self.assertEqual(payload["allowed_mentions"], {"parse": []})
      post = Poster(Response())
      send(b"zip", "logs.zip", "", SUMMARY, url=URL, post=post, thread_dir=Path(directory))
      self.assertIn("Follow-up: not requested", post.calls[0]["payload"]["content"])

  def test_a_bad_handle_is_refused_before_anything_is_sent(self):
    job = StarPortLogSender(lambda **_: ("logs.zip", b"zip"), sender=mock.Mock(), summary=lambda: SUMMARY, url=lambda: URL, official=lambda: True)
    with self.assertRaises(SendRejected):
      job.start("hi", "not a handle")
    self.assertIsNone(job._thread)

  def test_a_failed_fork_check_is_raised_and_retried(self):
    official = mock.Mock(side_effect=[OSError("no metadata"), True])
    job = StarPortLogSender(lambda **_: ("logs.zip", b"zip"), sender=mock.Mock(), summary=lambda: SUMMARY, url=lambda: URL, official=official)
    with self.assertRaises(OSError):
      job.status()
    self.assertFalse(job.status()["fork"])

  def test_custom_forks_are_flagged_but_can_still_send(self):
    from openpilot.starpilot.system.starport.bugsink_transport import is_official_repo, repo_name
    for origin, repo in (("https://github.com/StarPilotHQ/StarPilot.git", "StarPilotHQ/StarPilot"),
                         ("git@github.com:starpilothq/starpilot", "starpilothq/starpilot"),
                         ("https://user:token@github.com/dirwin31/openpilot.git", "dirwin31/openpilot"),
                         ("https://evil.com/github.com/StarPilotHQ/StarPilot", "other"), ("", "unknown"), (None, "unknown")):
      self.assertEqual(repo_name(origin), repo, origin)
    self.assertTrue(is_official_repo("StarPilotHQ/StarPilot"))
    self.assertTrue(is_official_repo("starpilothq/openpilot"))
    self.assertFalse(is_official_repo("dirwin31/openpilot"))

    sender = mock.Mock(return_value=None)
    job = StarPortLogSender(lambda **_: ("logs.zip", b"zip"), sender=sender, summary=lambda: SUMMARY, url=lambda: URL,
                            official=lambda: False)
    self.assertEqual(job.status()["fork"], True)
    self.assertEqual(job.status()["available"], True)
    job.start("hi")
    assert job._thread is not None
    job._thread.join(2)
    self.assertEqual(job.status()["state"], "sent")
    sender.assert_called_once()


if __name__ == "__main__":
  unittest.main()
