import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from openpilot.starpilot.galaxy import zerog_source as source


class TestSourceBuild(TestCase):
  def setUp(self):
    temp = TemporaryDirectory()
    self.addCleanup(temp.cleanup)
    self.root = Path(temp.name)
    self.repo = self.root / "origin"
    self.output = self.root / "candidate"
    self.repo.mkdir()
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    patch = mock.patch.dict(os.environ, dict(clean, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"), clear=True)
    patch.start()
    self.addCleanup(patch.stop)
    source.git(self.repo, "init", "--quiet")
    for name in ["prebuilt", "prebuilt.json", "one.py", "delete.me"]:
      (self.repo / name).write_text("value = 1\n")
    source.git(self.repo, "add", ".")
    tree = source.git(self.repo, "write-tree").decode().strip()
    self.base = source.git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                           "commit-tree", tree, "-m", "Fixture").decode().strip()
    source.git(self.repo, "update-ref", "--no-deref", "HEAD", self.base)
    (self.repo / "one.py").write_text("local edits")
    self.index = (self.repo / ".git/index").read_bytes()

  def module(self, key, path, text, deleted=()):
    root = self.root / key
    dest = root / "files" / path
    dest.parent.mkdir(parents=True)
    dest.write_text(text)
    (root / "module.json").write_text(json.dumps({"base": self.base, "deleted": deleted}))
    return root

  def tearDown(self):
    self.assertEqual((self.repo / "one.py").read_text(), "local edits")
    self.assertEqual((self.repo / ".git/index").read_bytes(), self.index)
    self.assertEqual((self.repo / ".git/HEAD").read_text().strip(), self.base)
    self.assertFalse(list(self.root.glob(".zerog-*")))

  def test_combined_checkout_does_not_execute_code_or_copy_local_edits(self):
    a = self.module("one", "src/feature.py", "raise RuntimeError()\n", ["delete.me"])
    b = self.module("two", "lib/common.h", "#pragma once\n")
    report = source.build(self.repo, [a, b], self.base, self.output)
    self.assertFalse(report["built"])
    self.assertEqual(report["changed"], ["delete.me", "lib/common.h", "src/feature.py"])
    self.assertEqual((self.output / "one.py").read_text(), "value = 1\n")
    self.assertEqual((self.output / "lib/common.h").read_text(), "#pragma once\n")
    self.assertEqual(source.git(self.output, "write-tree").decode().strip(), report["tree"])
    for name in ("prebuilt", "prebuilt.json", "delete.me"):
      self.assertFalse((self.output / name).exists())
    with self.assertRaisesRegex(ValueError, "new output"):
      source.build(self.repo, [a], self.base, self.output)

  def test_merge_conflict_identifies_the_file_and_discards_the_tree(self):
    a = self.module("one", "one.py", "value = 2\n")
    b = self.module("two", "one.py", "value = 3\n")
    with self.assertRaisesRegex(ValueError, "conflict in two.*one.py"):
      source.build(self.repo, [a, b], self.base, self.output)
    self.assertFalse(self.output.exists())

  def test_invalid_source_link_and_generated_output_are_rejected(self):
    a = self.module("one", "one.py", "if !\n")
    with self.assertRaises(SyntaxError):
      source.build(self.repo, [a], self.base, self.output)
    b = self.module("two", "openpilot/cereal/gen/cpp/custom.capnp.h", "stale")
    with self.assertRaisesRegex(ValueError, "Unsupported"):
      source.build(self.repo, [b], self.base, self.output)
    (a / "files").rename(a / "original")
    (a / "files").symlink_to(a / "original", target_is_directory=True)
    with self.assertRaisesRegex(ValueError, "Symlinks"):
      source.build(self.repo, [a], self.base, self.output)
    self.assertFalse(self.output.exists())

  def test_failed_builder_cannot_publish_a_partial_tree(self):
    a = self.module("one", "one.py", "value = 2\n")
    real = subprocess.run

    def run(args, **kwargs):
      if args[0] == "scons":
        self.assertNotIn("GIT_DIR", kwargs["env"])
        self.assertNotEqual(kwargs["cwd"], self.repo)
        raise subprocess.CalledProcessError(1, args)
      return real(args, **kwargs)

    with mock.patch.object(subprocess, "run", run), self.assertRaises(subprocess.CalledProcessError):
      source.build(self.repo, [a], self.base, self.output, run_build=True)
    self.assertFalse(self.output.exists())

  def test_pack_port_combines_sources_and_pins_the_target(self):
    meta = self.root / "details.json"
    meta.write_text(json.dumps({"id": "port", "name": "Port", "author": "Test", "description": "Fixture", "version": "1.2.3",
                                "categories": ["Vehicle Specific"]}))
    dest = self.root / "port"
    name = "opendbc_repo/opendbc/car/torque_data/override.toml"
    a = self.module("one", name, "value = 2\n")
    b = self.module("two", "openpilot/starpilot/car/dodge/model.json", "{}")
    with self.assertRaisesRegex(ValueError, "experimental"):
      source.pack_port(self.repo, [a, b], dest, meta, ["DODGE_INTREPID_2003"], True, [])
    meta.write_text(json.dumps(dict(json.loads(meta.read_bytes()), experimental=True)))
    report = source.pack_port(self.repo, [a, b], dest, meta, ["DODGE_INTREPID_2003"], True, [])
    self.assertEqual(report["files"], 2)
    self.assertEqual((dest / "files" / name).read_text(), "value = 2\n")
    data = json.loads((dest / "module.json").read_bytes())
    self.assertEqual(data["categories"], ["Vehicle Specific"])
    self.assertTrue(data["experimental"])
    meta.write_text(json.dumps(dict(json.loads(meta.read_bytes()), id="other", experimental=False)))
    other = self.root / "other"
    source.pack_port(self.repo, [a, b], other, meta, ["DODGE_INTREPID_2003"], True, [])
    self.assertIs(json.loads((other / "module.json").read_bytes())["experimental"], False)
    self.assertEqual(data["base"], self.base)
    self.assertEqual(data["port"], {"platforms": ["DODGE_INTREPID_2003"], "firmware": {}, "dashcam": True})

  def test_pack_port_names_every_unsupported_change_and_writes_nothing(self):
    a = self.module("one", "custom.capnp", "schema")
    b = self.module("two", "one.py", "value = 4")
    meta = self.root / "details.json"
    meta.write_text(json.dumps({"id": "port", "experimental": True}))
    dest = self.root / "port"
    with self.assertRaisesRegex(ValueError, "custom.capnp.*one.py"):
      source.pack_port(self.repo, [a, b], dest, meta, ["DODGE_INTREPID_2003"], True, [])
    self.assertFalse(dest.exists())

  def test_old_tree_uses_three_way_merge_on_current_paths(self):
    env = dict(os.environ, GIT_INDEX_FILE=str(self.root / "tree-index"))

    def snapshot(path, contents):
      source.git(self.repo, "read-tree", self.base, env=env)
      blob = source.git(self.repo, "hash-object", "-w", "--stdin", data=contents.encode()).decode().strip()
      source.git(self.repo, "update-index", "--add", "--cacheinfo", "100644", blob, path, env=env)
      tree = source.git(self.repo, "write-tree", env=env).decode().strip()
      return source.git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit-tree", tree, "-p", self.base, "-m", "Fixture").decode().strip()

    path = "selfdrive/ui/layout.py"
    current = "openpilot/" + path
    before = "version = 1\n\n\n\ncolor = 1\n"
    old = snapshot(path, before)
    target = snapshot(current, before.replace("version = 1", "version = 2"))
    layer = self.module("layer", path, before.replace("color = 1", "color = 3"))
    (layer / "module.json").write_text(json.dumps({"base": old}))
    (layer / "files/one.py").write_text("value = 8\n")
    report = source.build(self.repo, [layer], target, self.output)
    self.assertEqual(report["modules"][0]["relocated"], {path: current})
    self.assertEqual((self.output / current).read_text(), "version = 2\n\n\n\ncolor = 3\n")
    self.assertFalse((self.output / path).exists())
    self.assertEqual((self.output / "one.py").read_text(), "value = 8\n")
    conflict = snapshot(current, before.replace("color = 1", "color = 9"))
    with self.assertRaisesRegex(ValueError, current):
      source.compose(self.repo, [layer], conflict, None)
    duplicate = layer / "files" / current
    duplicate.parent.mkdir(parents=True)
    duplicate.write_text(before)
    with self.assertRaisesRegex(ValueError, "both the old and new"):
      source.compose(self.repo, [layer], target, None)

  def test_native_checks_only_for_trusted_safety_builds(self):
    with mock.patch.object(source.subprocess, "run") as run:
      env = {"HOME": "/tmp"}
      source.check_native_build(Path("."), ["openpilot/selfdrive/ui/ui.py"], env)
      run.assert_not_called()
      source.check_native_build(Path("."), ["opendbc_repo/opendbc/safety/ignition.h"], env)
      assert run.call_args.args[0][-1] == "safety-all"
      assert run.call_args.kwargs["check"]
      assert run.call_args.kwargs["env"]["SAFETY_UBSAN_TRAP"] == "1"
      run.side_effect = subprocess.CalledProcessError(1, "safety")
      with self.assertRaises(subprocess.CalledProcessError):
        source.check_native_build(Path("."), ["panda/board/main.c"], env)
