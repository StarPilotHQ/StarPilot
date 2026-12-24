"""Command line: python -m openpilot.starpilot.system.carplay_guidance {status,enable,disable,install}"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from openpilot.starpilot.system.carplay_guidance import credentials
from openpilot.starpilot.system.carplay_guidance.report import credential_state, status
from openpilot.starpilot.system.carplay_guidance.settings import Layout, set_enabled


def main(arguments: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(prog='carplay_guidance', description='Turn guidance from an iPhone over wireless CarPlay. Off by default.')
  parser.add_argument('--storage', type=Path, help='use this directory instead of StarPilot storage')
  commands = parser.add_subparsers(dest='command', required=True)
  commands.add_parser('status', help='show whether it is on, what it is doing and how far the last connection got')
  commands.add_parser('enable', help='turn it on')
  commands.add_parser('disable', help='turn it off')
  install = commands.add_parser('install', help='check and copy in your accessory key and certificate')
  install.add_argument('key', type=Path, help='P-256 private key, PEM or DER, without a password')
  install.add_argument('certificate', type=Path, help='its certificate, PKCS#7 or X.509, PEM or DER')
  args = parser.parse_args(arguments)
  layout = Layout(args.storage) if args.storage else Layout.default()
  try:
    if args.command == 'status':
      print(json.dumps(status(layout, time.monotonic()), indent=2))
    elif args.command == 'install':
      credentials.install(layout.credentials, args.key, args.certificate)
      print('Accessory key and certificate installed.')
    else:
      set_enabled(args.command == 'enable', layout)
      print(f'CarPlay guidance {args.command}d.')
      if args.command == 'enable' and (state := credential_state(layout)) != 'installed':
        print(f'It will wait for the accessory key and certificate: {state}.')
  except credentials.CredentialError as error:
    print(f'Not installed: {error}.', file=sys.stderr)
    return 1
  except OSError as error:
    print(f'Storage error: {error.strerror}.', file=sys.stderr)
    return 1
  return 0


if __name__ == '__main__':
  sys.exit(main())
