"""Motion metadata requires a live local session before and after storage I/O."""

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
from openpilot.starpilot.galaxy.sentry_events import SentryEvents
from openpilot.starpilot.galaxy.server import make_server
from openpilot.starpilot.sentry_mode.storage import EventStore


class SentryEventsHTTPTest(unittest.TestCase):
  def test_auth_before_read_and_recheck_after_logout(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory).resolve()
      store = EventStore(root / "events")
      receipt = store.record("alarm", 123, permitted=lambda: True, images={"wide": b"\xff\xd8test\xff\xd9"})
      store.save_clip(receipt.event_id, [b"clip"])
      nal = b"\x00\x00\x01"
      sample = nal + b"\x67\x42\x00\x1f" + nal + b"\x68\x12" + nal + b"\x65\x01"
      store.save_clip(receipt.event_id, [sample], "cabin", (640, 360))
      movie = "/api/sentry/video/" + receipt.event_id + "/cabin"
      video = "/api/sentry/clip/" + receipt.event_id
      access = GalaxyAccessOwner(root / "access")
      calls = []
      entered, release = threading.Event(), threading.Event()
      release.set()

      class PausedEvents:
        def video(self, event_id, camera):
          return SentryEvents(store).video(event_id, camera)

        def clip(self, event_id):
          return SentryEvents(store).clip(event_id)

        def snapshot(self):
          calls.append(True)
          result = SentryEvents(store).snapshot()
          entered.set()
          release.wait(2)
          return result

      server = make_server(port=0, owner=access, sentry_events=PausedEvents())
      worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
      worker.start()

      def request(path, *, cookie=None, payload=None, forwarded=True):
        # Exercise the password-backed forwarded path.
        headers = {**({"Forwarded": "for=203.0.113.8"} if forwarded else {}), **({"Cookie": cookie} if cookie else {})}
        if path == movie:
          headers["Range"] = "bytes=4-7"
        if payload is not None:
          headers.update({"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}"})
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
          connection.request("GET" if payload is None else "POST", path,
                             None if payload is None else json.dumps(payload), headers)
          response = connection.getresponse()
          return response.status, response.read(), dict(response.getheaders())
        finally:
          connection.close()

      try:
        route = "/api/sentry/events"
        self.assertEqual(request(route)[0], 503)
        access.configure("password123", lambda: True)
        self.assertEqual(request(route)[0], 401)
        # Clips never cross a tunnel or proxy, signed in or not.
        self.assertEqual(request(video)[0], 403)
        self.assertEqual(request(movie)[0], 403)
        self.assertEqual(calls, [])
        status, _, headers = request("/api/auth/login", payload={"password": "password123"})
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        for path in (movie, video):
          self.assertEqual(request(path, cookie=cookie)[0], 403)
        self.assertEqual(request(movie, forwarded=False)[0], 401)
        _, _, headers = request("/api/auth/session", forwarded=False)
        local = headers["Set-Cookie"].split(";", 1)[0]
        status, body, headers = request(movie, cookie=local, forwarded=False)
        self.assertEqual((status, body, headers["Content-Type"]), (206, b"ftyp", "video/mp4"))
        status, body, headers = request(video, cookie=local, forwarded=False)
        self.assertEqual((status, body, headers["Cache-Control"]), (200, b"clip", "no-store"))
        status, body, headers = request(route, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        result = json.loads(body)
        self.assertEqual(result["events"][0]["eventId"], receipt.event_id)
        self.assertNotIn(b"sessionId", body)
        self.assertNotIn(b"monoTimeNs", body)
        self.assertNotIn(str(root).encode(), body)

        release.clear()
        entered.clear()
        responses = []
        pending = threading.Thread(target=lambda: responses.append(request(route, cookie=cookie)))
        pending.start()
        try:
          self.assertTrue(entered.wait(1))
          self.assertEqual(request("/api/auth/logout", cookie=cookie, payload={})[0], 200)
        finally:
          release.set()
          pending.join(2)
        self.assertEqual(responses[0][0], 401)
        self.assertNotIn(receipt.event_id.encode(), responses[0][1])
      finally:
        release.set()
        server.shutdown()
        worker.join(2)
        server.server_close()


if __name__ == "__main__":
  unittest.main()
