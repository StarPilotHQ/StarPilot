import json
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.parse import quote

import pytest

from openpilot.starpilot import zerog as runtime
from openpilot.starpilot.galaxy import zerog as zg, zerog_popularity as popularity
from openpilot.starpilot.galaxy.auth import LocalSessions

SECRET = "local-test-value"
COMMIT = "a" * 40


@pytest.mark.parametrize("host, project", [("github", "owner/custom-repo"), ("gitlab", "team/test/ZeroG")])
def test_private_install(tmp_path, host, project, monkeypatch):
  monkeypatch.setattr(runtime, "ROOT", tmp_path)
  github = host == "github"
  api = "https://api.github.com/repos/owner/custom-repo" if github else "https://gitlab.com/api/v4/projects/team%2Ftest%2FZeroG"
  branch = api + ("/branches/" if github else "/repository/branches/") + "test%2Fone"
  auth = {"Authorization": "Bearer " + SECRET} if github else {"PRIVATE-TOKEN": SECRET}
  theme = zg.encode({"palette": {"text": "#FFFF00FF", "cardFill": "#974FD3FF", "cardBorder": "#101010FF"}})
  module = {"id": "test", "experimental": False, "author": "Test", "name": "Test", "description": "Test", "version": "1.0.0",
            "files": [{"path": "theme.json", "size": len(theme), "sha256": zg.digest(theme)}]}
  files = {"zerog.json": zg.encode({"format": 1, "name": "Test", "modules": [module]}), "modules/test/files/theme.json": theme}
  calls = []

  def fetch(url, *_, headers):
    calls.append(url)
    assert SECRET not in url
    if url == api:
      assert headers == auth
      return zg.encode({"default_branch": "test/one"})
    if url == branch:
      assert headers == auth
      return zg.encode({"commit": {"sha" if github else "id": COMMIT}})
    for path, content in files.items():
      suffix = "/contents/" + path if github else "/repository/files/" + quote(path, safe="") + "/raw"
      if url == api + suffix + "?ref=" + COMMIT:
        assert headers == (dict(auth, Accept="application/vnd.github.raw+json") if github else auth)
        return content
    pytest.fail("Unexpected repository request")

  session = {}
  def manage(action=None, *, local=True, tokens=session, **kwargs):
    def request(payload):
      result = zg.manage(payload, lambda: True, lambda: None, tmp_path, fetch, local=local, tokens=tokens)
      assert SECRET not in json.dumps(result)
      return result
    state = request(None)
    if action:
      return request(dict(action=action, revision=state["revision"], **kwargs))
    return state

  args = {"host": host, "ref": project, "token": SECRET}
  with pytest.raises(zg.Invalid, match="directly"):
    manage("inspect", **args, local=False)
  with pytest.raises(zg.Invalid, match="same provider"):
    manage("inspect", host="gitlab" if github else "github", ref=f"https://{host}.com/{project}", token=SECRET)
  assert not calls
  source = manage("inspect", **args)["source"]
  assert source == manage("inspect", **{**args, "ref": project + "@"})["source"]
  assert not session
  sid = source["id"]
  trust = f"{host}.com/{project}@{COMMIT}#"
  with pytest.raises(zg.Invalid, match="trust"):
    manage("add", **args, trust="wrong")
  assert not session
  state = manage("add", **args, trust=trust)
  assert state["sources"][-1]["private"] and state["sources"][-1]["connected"]
  assert not manage(tokens={})["sources"][0]["connected"]
  with pytest.raises(zg.Invalid, match="Reconnect"):
    manage("refresh", source=sid, local=False)
  manage("refresh", source=sid)
  assert manage("install", source=sid, id="test", trust=trust + "test")["installed"][0]["enabled"]
  assert not popularity.active_keys()
  assert all(SECRET.encode() not in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
  count = len(calls)
  assert not manage("disconnect", source=sid)["sources"][0]["connected"]
  assert not session
  with pytest.raises(zg.Invalid, match="Reconnect"):
    manage("refresh", source=sid)
  assert manage()["installed"][0]["enabled"] and len(calls) == count
  manage("add", **args, trust=trust)
  manage("uninstall", source=sid, id="test")
  manage("remove", source=sid)
  assert not session


def test_private_shorthand_never_probes_another_repo(tmp_path, monkeypatch):
  api = "https://api.github.com/repos/owner/custom-repo"
  opener = Mock()
  opener.open.side_effect = HTTPError(api, 404, SECRET, {}, None)
  monkeypatch.setattr(zg, "build_opener", lambda policy: opener)
  def manage(payload=None):
    return zg.manage(payload, lambda: True, lambda: None, tmp_path, local=True, tokens={})
  with pytest.raises(zg.Invalid, match="Private repository returned HTTP 404"):
    manage({"action": "inspect", "revision": manage()["revision"], "host": "github", "ref": "owner/custom-repo", "token": SECRET})
  opener.open.assert_called_once()
  assert opener.open.call_args.args[0].full_url == api


def test_credential_scope_and_redaction(monkeypatch):
  source = {"host": "github", "project": "owner/repo", "commit": COMMIT}
  for url in ("https://example.org/", "https://api.github.com/repos/owner/repo2", "https://api.github.com/repos/owner/repo/branches/../bad",
              zg.raw_url(source, "modules/../secret"), zg.raw_url(source, "other"), zg.raw_url(dict(source, commit="main"), "zerog.json")):
    with pytest.raises(zg.Invalid):
      zg.private_request("github", "owner/repo", SECRET, url)
  for bad in (SECRET + "\n", "glpat-" + SECRET, "", True):
    with pytest.raises(zg.Invalid):
      zg.private_request("github", "owner/repo", bad, zg.raw_url(source, "zerog.json"))
  with pytest.raises(zg.Invalid):
    zg.source_ref("github", "ghp_" + SECRET)
  url, headers = zg.private_request("github", "owner/repo", SECRET, zg.raw_url(source, "zerog.json"))
  opener = Mock()
  opener.open.side_effect = HTTPError(url, 302, SECRET, {}, None)
  monkeypatch.setattr(zg, "build_opener", lambda policy: opener if policy is zg.NoRedirect else None)
  with pytest.raises(zg.Invalid, match="HTTP 302") as exc:
    zg.download(url, 10, lambda: True, 0, headers=headers)
  assert SECRET not in str(exc.value)
  opener.open.assert_called_once()


def test_per_browser_expiry():
  now = 0
  sessions = LocalSessions(lambda: now)
  first, other = sessions.create(b"local"), sessions.create(b"local")
  sessions.source_tokens(first, b"local")["repo"] = SECRET
  assert not sessions.source_tokens(other, b"local")
  assert sessions.source_tokens(first, b"remote") is None
  sessions.revoke(first)
  assert sessions.source_tokens(first, b"local") is None
  sessions.source_tokens(other, b"local")["repo"] = SECRET
  now += sessions.LIFETIME
  assert sessions.source_tokens(other, b"local") is None
