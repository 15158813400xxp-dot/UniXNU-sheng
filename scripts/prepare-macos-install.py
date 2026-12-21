#!/usr/bin/env python3
"""Prepare a fresh macOS Data seed and signed root windows for sheng packaging."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import tomllib

DEVICE = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get('UNIXNU_ROOT') or
            (DEVICE / tomllib.loads((DEVICE / 'board.toml').read_text())['package']['unixnu'])).resolve()
sys.path.insert(0, str(ROOT / 'scripts'))
from unixnu.cli import parser as cli_parser, prepare
from unixnu.config import Context
from unixnu.ipsw import Ipsw
from unixnu.userdata import disk_blocks, image_size

AWAKE_DAEMON_LABEL = 'org.unixnu.desktop-awake'
PMSET_DAEMON_LABEL = 'org.unixnu.pmset-awake'


def write_root_file(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    path.write_bytes(data)
    os.chown(path, 0, 0)
    path.chmod(mode)


def patch_awake_seed(seed, core, user):
    """Patch a packed macOS Data seed: unlock automatic login, keep the display awake."""
    sys.path.insert(0, str(core / 'drivers/DarwinBoot/Test'))
    import packed_ramdisk
    logical, extents = packed_ramdisk.regions(seed.read_bytes())
    with tempfile.TemporaryDirectory(prefix='awake-seed-', dir=str(seed.parent)) as td:
        raw = Path(td) / 'seed.raw'
        with raw.open('wb') as handle:
            handle.truncate(logical)
            for offset, data in extents:
                handle.seek(offset)
                handle.write(data)
        mount = Path(td) / 'mount'
        mount.mkdir()
        attached = plistlib.loads(subprocess.check_output([
            'hdiutil', 'attach', '-imagekey', 'diskimage-class=CRawDiskImage', '-nobrowse',
            '-owners', 'off', '-mountpoint', str(mount), '-plist', str(raw)]))
        device = attached['system-entities'][0]['dev-entry']
        try:
            prefs_path = mount / 'Library/Preferences/com.apple.loginwindow.plist'
            prefs = plistlib.loads(prefs_path.read_bytes()) if prefs_path.is_file() else {}
            prefs['autoLoginUser'] = user
            prefs['autoLoginUserScreenLocked'] = False
            write_root_file(prefs_path, plistlib.dumps(prefs, fmt=plistlib.FMT_BINARY), 0o644)
            daemons = mount / 'Library/LaunchDaemons'
            daemons.mkdir(parents=True, exist_ok=True)
            awake = dict(Label=AWAKE_DAEMON_LABEL, RunAtLoad=True, KeepAlive=True,
                         ProgramArguments=['/usr/bin/caffeinate', '-d', '-i', '-s'])
            write_root_file(daemons / (AWAKE_DAEMON_LABEL + '.plist'),
                            plistlib.dumps(awake, fmt=plistlib.FMT_XML), 0o644)
            pmset = dict(Label=PMSET_DAEMON_LABEL, RunAtLoad=True,
                         ProgramArguments=['/bin/sh', '-c',
                                           'sleep 10; exec /usr/bin/pmset -a displaysleep 0 sleep 0 disksleep 0'])
            write_root_file(daemons / (PMSET_DAEMON_LABEL + '.plist'),
                            plistlib.dumps(pmset, fmt=plistlib.FMT_XML), 0o644)
        finally:
            subprocess.run(['hdiutil', 'detach', device], check=True)
        with raw.open('rb') as handle:
            header = handle.read(4096)
        if header[32:36] != b'NXSB':
            raise SystemExit('The edited seed is no APFS container any more')
        output = Path(td) / 'data.dbr'
        packed_ramdisk.pack(raw, output)
        uid = int(os.environ.get('SUDO_UID') or os.getuid())
        gid = int(os.environ.get('SUDO_GID') or os.getgid())
        os.chown(output, uid, gid)
        output.chmod(0o644)
        output.replace(seed)
    print(f'{seed}: automatic login unlocked, display sleep disabled, caffeinate daemon installed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reuse-policies', action='store_true', help='use the selected profile\'s signed root headers and public key')
    args = parser.parse_args()
    subprocess.run([sys.executable, str(DEVICE / 'scripts/extract-files.py'),
                    '--device', str(DEVICE)], check=True)
    subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] /
                                      'drivers/Ath12kWifi/tools/fetch-sources.py')], check=True)
    ctx = Context(cli_parser().parse_args(['build', 'kernel', '-D', str(Path(__file__).resolve().parents[1]),
                                      '--os', 'macos-27']))
    prepare(ctx, ['kernel'])
    source = Ipsw(ctx)
    runtime = ctx.work / 'runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    seed = Path(ctx.args.data_ramdisk).expanduser().resolve() if ctx.args.data_ramdisk else runtime / 'data.dbr'
    if ctx.args.data_ramdisk and not seed.is_file():
        raise SystemExit(f'Preserved Data seed not found: {seed}')
    if not seed.exists():
        password = os.environ.get('UNIXNU_LAB_PASSWORD', '')
        if not password or '\0' in password:
            raise SystemExit('Set UNIXNU_LAB_PASSWORD to create the macOS administrator account')
        subprocess.run(['sudo', sys.executable, str(ROOT / 'scripts/make-macos-data-seed.py'),
                        str(source.disk_image('OS')), str(seed), '--gib',
                        str(ctx.board['payload']['runtime']['data_gib']), '--skip-setup',
                        '--user-stdin', '--auto-login'],
                       input=json.dumps({'name': 'unixnu', 'password': password}).encode(), check=True)
        subprocess.run(['sudo', 'chown', str(os.getuid()), str(seed)], check=True)
    subprocess.run(['sudo', sys.executable, str(Path(__file__).resolve()), '--awake-seed',
                    str(seed), str(ROOT), 'unixnu'], check=True)
    policies = ctx.work / 'policies'
    shipped_policies = ctx.device / 'scripts/policies' / ctx.work.parent.name
    if args.reuse_policies:
        def has_policy_files(base):
            return all((base / window['name'] / name).is_file()
                       for window in ctx.board['userdata']['windows']
                       for name in ('manifest.header.bin', 'trusted-key.bin', 'verification.json'))
        if not has_policy_files(policies) and not has_policy_files(shipped_policies):
            raise SystemExit('Import the selected boot image policies with scripts/import-root-policies.py before reusing them')
        print('Reusing the selected profile signed root policy inputs.')
        return
    policies.mkdir(parents=True, exist_ok=True)
    for window in ctx.board['userdata']['windows']:
        name = window['name']
        image = source.disk_image(window['component'])
        raw = runtime / f'{name}.raw'
        size = image_size(image)
        try:
            with raw.open('wb') as output:
                for block in disk_blocks(image, size):
                    output.write(block)
            volume = ctx.board['root'][name.lower() + '_volume_uuid']
            subprocess.run([sys.executable, str(ROOT / 'scripts/make-root-policies.py'),
                            '--tree', str(ctx.tree), '--output', str(policies),
                            '--window', f'{name}={raw}:{volume}'], check=True)
        finally:
            raw.unlink(missing_ok=True)


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--awake-seed':
        patch_awake_seed(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4] if len(sys.argv) > 4 else 'unixnu')
    else:
        main()
