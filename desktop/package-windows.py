"""Package the independently staged preview or approved beta; never publish."""
import argparse
import json
import os
import shutil
import subprocess
import sys

from windows_signing import (CHANNELS, DESKTOP, channel_paths, installer_path,
                             checkout_commit, expected_thumbprint, require_signing_approval, sign_beta, verify)


def package(channel):
    if os.name != 'nt':
        raise RuntimeError('Package on Windows x64.')
    build, release = channel_paths(channel)
    app = build / 'FrameWeaver'
    manifest = json.loads((app / 'resources/runtime/BUILD-MANIFEST.json').read_text(encoding='utf-8'))
    if manifest.get('channel') != channel:
        raise RuntimeError('Staged runtime channel does not match packaging channel.')
    env = {**os.environ, 'CSC_IDENTITY_AUTO_DISCOVERY': 'false',
           'FRAMEWEAVER_SIGNING_PYTHON': sys.executable}
    # Do not inherit conventional PFX or auto-discovery credentials in either lane.
    for key in ('CSC_LINK', 'WIN_CSC_LINK', 'CSC_KEY_PASSWORD', 'WIN_CSC_KEY_PASSWORD',
                'CSC_NAME', 'CSC_FOR_PULL_REQUEST'):
        env.pop(key, None)
    if channel == 'beta':
        require_signing_approval()
        if manifest.get('source_commit') != checkout_commit(channel):
            raise RuntimeError('Beta staged runtime does not match the clean checkout.')
        expected_thumbprint()
    else:
        env.pop('FRAMEWEAVER_SIGNING_APPROVED', None)
        env.pop('FRAMEWEAVER_SIGNER_THUMBPRINT', None)
    # Generated channel-specific output only. Never mix previous smoke/manifest files.
    if release.exists():
        shutil.rmtree(release)
    release.mkdir(parents=True)
    config = 'electron-builder.windows.beta.json' if channel == 'beta' else 'electron-builder.windows.json'
    # Invoke the locally installed pinned builder directly, without cmd shell or npx download.
    node = shutil.which('node.exe') or shutil.which('node')
    module = DESKTOP / 'node_modules/electron-builder'
    metadata = module / 'package.json'
    if not node or not metadata.is_file():
        raise RuntimeError('Install the pinned electron-builder 26.17.0 first.')
    installed = json.loads(metadata.read_text(encoding='utf-8'))
    if installed.get('version') != '26.17.0':
        raise RuntimeError('Unexpected electron-builder version.')
    entry = installed.get('bin')
    entry = entry.get('electron-builder') if isinstance(entry, dict) else entry
    if not isinstance(entry, str):
        raise RuntimeError('Missing electron-builder CLI entry.')
    cli = (module / entry).resolve()
    if not cli.is_relative_to(module.resolve()) or not cli.is_file():
        raise RuntimeError('Invalid electron-builder CLI entry.')
    if channel == 'beta':
        # electron-builder does not necessarily sign a --prepackaged app.
        sign_beta(app / 'FrameWeaver.exe')
    subprocess.run([node, str(cli), '--config', config, '--prepackaged', str(app),
                    '--win', 'nsis', '--x64', '--publish', 'never'],
                   cwd=DESKTOP, env=env, check=True)
    verify(installer_path(release, channel), channel)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--channel', choices=CHANNELS, default='preview')
    package(parser.parse_args().channel)
