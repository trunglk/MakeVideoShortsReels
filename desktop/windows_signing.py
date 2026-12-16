"""Fail-closed Windows Authenticode policy; no key material is read or stored.

The expected thumbprint is an operator-approved public certificate identifier.
SignTool selects its non-exportable key through the current user's My store.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

CHANNELS = ('preview', 'beta')
DESKTOP = Path(__file__).resolve().parent
ROOT = DESKTOP.parent
THUMBPRINT_ENV = 'FRAMEWEAVER_SIGNER_THUMBPRINT'
TIMESTAMP_URL = 'http://timestamp.digicert.com'


def channel_paths(channel):
    if channel not in CHANNELS:
        raise ValueError('Unknown Windows distribution channel')
    suffix = '' if channel == 'preview' else '-beta'
    return DESKTOP / f'build-windows{suffix}', ROOT / f'release/windows-x64{suffix}'


def installer_path(release, channel):
    pattern = '*-Windows-x64-Setup.exe' if channel == 'preview' else '*-Windows-x64-beta-Setup.exe'
    files = list(release.glob(pattern))
    if len(files) != 1 or len(list(release.glob('*-Setup.exe'))) != 1 or not files[0].is_file():
        raise RuntimeError('Exactly one channel-specific installer is required.')
    return files[0]


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def checkout_commit(channel):
    result = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True)
    commit = result.stdout.strip() if result.returncode == 0 else None
    if channel == 'beta':
        if not commit or not re.fullmatch(r'[0-9a-f]{40}', commit):
            raise RuntimeError('Beta requires a Git checkout with a source commit.')
        dirty = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=normal'],
                               cwd=ROOT, capture_output=True, text=True, check=True)
        if dirty.stdout.strip():
            raise RuntimeError('Beta requires a clean checkout; review and commit changes first.')
    return commit


def require_signing_approval():
    if os.name != 'nt':
        raise RuntimeError('Beta signing requires a reviewed Windows signing workstation.')
    if os.environ.get('FRAMEWEAVER_SIGNING_APPROVED') != '1' or os.environ.get('GITHUB_ACTIONS') == 'true':
        raise RuntimeError('Beta signing is local-only and requires explicit operator approval.')


def expected_thumbprint():
    value = os.environ.get(THUMBPRINT_ENV, '').strip().upper()
    if not re.fullmatch(r'[0-9A-F]{40}', value):
        raise RuntimeError(f'Beta requires an approved 40-hex certificate thumbprint in {THUMBPRINT_ENV}.')
    return value


def signtool():
    # Explicitly configured Windows SDK executable or PATH; no auto-download.
    tool = os.environ.get('FRAMEWEAVER_SIGNTOOL') or shutil.which('signtool.exe')
    if not tool or not Path(tool).is_file():
        raise RuntimeError('Set FRAMEWEAVER_SIGNTOOL to the Windows SDK signtool.exe path.')
    return str(Path(tool).resolve())


def checked(command, **kwargs):
    result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8',
                            errors='replace', timeout=180, **kwargs)
    if result.returncode != 0:
        # SignTool exit 2 is a warning (including missing timestamp), not success.
        raise RuntimeError(f'{Path(command[0]).name} failed/warned (exit {result.returncode}): '
                           + result.stdout[-4000:] + result.stderr[-4000:])
    return result.stdout


def authenticode(path):
    # LiteralPath + env avoid interpolating a filename into PowerShell source.
    script = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$s=Get-AuthenticodeSignature -LiteralPath $env:FRAMEWEAVER_VERIFY_PATH
$c=$s.SignerCertificate
$t=$s.TimeStamperCertificate
[ordered]@{
    status=[string]$s.Status
    signature_type=[string]$s.SignatureType
    signer_subject=$c.Subject
    signer_issuer=$c.Issuer
    signer_thumbprint=$c.Thumbprint
    timestamp_subject=$t.Subject
    timestamp_thumbprint=$t.Thumbprint
} | ConvertTo-Json -Compress
"""
    shell = shutil.which('pwsh') or shutil.which('powershell.exe')
    if not shell:
        raise RuntimeError('PowerShell is required for Authenticode verification.')
    output = checked([shell, '-NoProfile', '-NonInteractive', '-Command', script],
                     env={**os.environ, 'FRAMEWEAVER_VERIFY_PATH': str(path.resolve())})
    try:
        evidence = json.loads(output)
    except (ValueError, TypeError) as exc:
        raise RuntimeError('Invalid PowerShell Authenticode response.') from exc
    if not isinstance(evidence, dict):
        raise RuntimeError('Invalid PowerShell Authenticode response.')
    return evidence


def verify(path, channel):
    if channel not in CHANNELS:
        raise ValueError('Unknown Windows distribution channel')
    path = Path(path)
    pin = expected_thumbprint() if channel == 'beta' else None
    before = sha256(path)
    evidence = authenticode(path)
    status = evidence.get('status')
    if channel == 'preview':
        if status != 'NotSigned':
            raise RuntimeError(f'Preview requires NotSigned, got {status!r}.')
    else:
        if status != 'Valid' or evidence.get('signature_type') != 'Authenticode':
            raise RuntimeError(f'Beta requires a valid embedded Authenticode signature, got {status!r}.')
        if (evidence.get('signer_thumbprint') or '').upper() != pin:
            raise RuntimeError('Beta signer does not match the approved certificate thumbprint.')
        if not evidence.get('signer_subject') or not evidence.get('signer_issuer'):
            raise RuntimeError('Beta signer identity is missing.')
        if evidence['signer_subject'] == evidence['signer_issuer']:
            raise RuntimeError('Self-issued signing certificate is not permitted for beta.')
        if not evidence.get('timestamp_subject') or not evidence.get('timestamp_thumbprint'):
            raise RuntimeError('Beta requires a timestamp countersignature.')
        # /pa: Authenticode policy, /all: all embedded signatures,
        # /tw: warn on missing timestamp. Any warning/failure aborts.
        checked([signtool(), 'verify', '/pa', '/all', '/tw', '/v', str(path.resolve())])
    if sha256(path) != before:
        raise RuntimeError('File changed during Authenticode verification.')
    return {**evidence, 'sha256': before, 'timestamp_verified': channel == 'beta'}


def sign_beta(path):
    require_signing_approval()
    pin = expected_thumbprint()
    # SHA1 is the certificate-store selector, not the file digest.
    checked([signtool(), 'sign', '/s', 'My', '/sha1', pin, '/fd', 'SHA256',
             '/tr', TIMESTAMP_URL, '/td', 'SHA256', str(Path(path).resolve())])
    return verify(path, 'beta')


def validate_smoke(report, installer_evidence, channel, source_commit):
    if (report.get('channel') != channel or report.get('signed') is not (channel == 'beta')
            or report.get('source_commit') != source_commit
            or report.get('installer_sha256') != installer_evidence['sha256']
            or report.get('installer_authenticode') != installer_evidence):
        raise RuntimeError('Smoke report is stale or mismatched (channel, commit, signature or hash).')
    for field in ('installed_app_startup', 'unicode_paths', 'app_crash_cleanup',
                  'muse_fresh_install', 'muse_autostart_without_reinstall',
                  'data_preserved_on_uninstall'):
        if report.get(field) is not True:
            raise RuntimeError(f'Windows smoke did not pass: {field}')
    if channel == 'beta':
        for field in ('installed_app_authenticode', 'uninstaller_authenticode'):
            evidence = report.get(field)
            if (not isinstance(evidence, dict) or evidence.get('status') != 'Valid'
                    or evidence.get('signature_type') != 'Authenticode'
                    or evidence.get('timestamp_verified') is not True
                    or (evidence.get('signer_thumbprint') or '').upper() != expected_thumbprint()
                    or not evidence.get('signer_subject') or not evidence.get('signer_issuer')
                    or evidence['signer_subject'] == evidence['signer_issuer']
                    or not evidence.get('timestamp_subject') or not evidence.get('timestamp_thumbprint')
                    or not re.fullmatch(r'[0-9a-f]{64}', evidence.get('sha256', ''))):
                raise RuntimeError(f'Missing valid beta smoke signature evidence: {field}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('sign-beta', 'verify-beta', 'verify-preview'))
    parser.add_argument('path', type=Path)
    args = parser.parse_args()
    result = (sign_beta(args.path) if args.operation == 'sign-beta'
              else verify(args.path, args.operation.removeprefix('verify-')))
    print(json.dumps(result, ensure_ascii=False))
