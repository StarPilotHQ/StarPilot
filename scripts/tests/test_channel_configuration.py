import ast
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[2]


class ChannelConfigurationTest(unittest.TestCase):
  def test_release_channels_keep_ci_and_published_receipt_gate(self):
    push_branches = ('StarPilot', 'Dom', 'stable', 'dev')
    for name in ('tests.yaml', 'safety.yaml', 'docs.yaml', 'flm-offroad.yaml', 'galaxy-phone-bridge.yaml'):
      source = (ROOT / '.github/workflows' / name).read_text()
      triggers = source.split('\nconcurrency:', 1)[0].split('\npermissions:', 1)[0]
      push = triggers.split('  push:', 1)[1].split('  pull_request:', 1)[0]
      for branch in push_branches:
        with self.subTest(workflow=name, branch=branch):
          self.assertRegex(push, rf'\b{branch}\b')
      with self.subTest(workflow=name):
        self.assertNotRegex(push, r'\btesting\b')
        self.assertIn('  workflow_dispatch:', triggers)

    tests = (ROOT / '.github/workflows/tests.yaml').read_text()
    receipt = tests.split('- name: Validate published device build receipt', 1)[1].split('    - name:', 1)[0]
    push_guard = next(line for line in receipt.splitlines() if "github.event_name == 'push'" in line)
    for branch in push_branches:
      self.assertIn(f"refs/heads/{branch}'", push_guard)
    self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/testing'", receipt)
    self.assertIn("github.event_name == 'pull_request' && github.base_ref == 'stable'", receipt)
    self.assertIn('tools/ci/check_prebuilt_receipt.py --revision HEAD', receipt)

  def test_pretty_channel_names_do_not_change_release_or_tested_policy(self):
    source = ast.parse((ROOT / 'openpilot/common/version.py').read_text())
    assignments = [node for node in source.body if isinstance(node, ast.Assign) and
                   any(isinstance(target, ast.Name) and target.id in ('RELEASE_BRANCHES', 'TESTED_BRANCHES')
                       for target in node.targets)]
    values = {}
    exec(compile(ast.Module(body=assignments, type_ignores=[]), '<release-policy>', 'exec'), {}, values)
    for name in ('RELEASE_BRANCHES', 'TESTED_BRANCHES'):
      self.assertTrue(set(values[name]).isdisjoint({'stable', 'testing', 'dev', 'Dom', 'StarPilot'}))

  def test_launcher_and_updater_share_exact_legacy_pins(self):
    source = ast.parse((ROOT / 'openpilot/system/updated/updated.py').read_text())
    assignment = next(node for node in source.body if isinstance(node, ast.Assign) and
                      any(isinstance(target, ast.Name) and target.id == 'TRUSTED_LEGACY_RELEASES' for target in node.targets))
    values = {}
    exec(compile(ast.Module(body=[assignment], type_ignores=[]), '<legacy-pins>', 'exec'), {}, values)
    pins = values['TRUSTED_LEGACY_RELEASES']
    launcher = (ROOT / 'launch_chffrplus.sh').read_text()
    declared = set(re.findall(r'TRUSTED_LEGACY_(?:STARPILOT_COMMIT|STABLE_MIGRATION)="([0-9a-f]{40})"', launcher))
    self.assertEqual(declared, set().union(*pins.values()))
    self.assertEqual(set(pins), {'StarPilot', 'stable'})
    self.assertEqual(len(pins['stable']), 1)
    self.assertLessEqual(pins['stable'], pins['StarPilot'])


if __name__ == '__main__':
  unittest.main()
