"""Fail-closed wheel acquisition for the packaged CPython 3.12 runtime.

Only repository-reviewed hashes are trusted. Never derive an allowlist from a
downloaded wheelhouse or from a build manifest.
"""
import hashlib
import os
from pathlib import Path
import re
import tempfile


PLATFORMS = {
    'windows-x64': 'win_amd64',
    'macos-x64': 'macosx_13_0_x86_64',
    'macos-arm64': 'macosx_13_0_arm64',
}
PIN = r'[A-Za-z0-9][A-Za-z0-9_.-]*==[A-Za-z0-9][A-Za-z0-9_.+!-]*'
HASHED = re.compile(rf'({PIN}) --hash=sha256:([0-9a-f]{{64}}) # ([A-Za-z0-9_.+-]+\.whl)')
DESKTOP = Path(__file__).resolve().parent


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def lines(raw):
    return [line.strip() for line in raw.decode('utf-8').splitlines()
            if line.strip() and not line.lstrip().startswith('#')]


def load_lock(desktop, target):
    """Strictly parse the reviewed lock and reject drift from the shared pins."""
    if target not in PLATFORMS:
        raise ValueError(f'Unsupported wheel target: {target}')
    lock = desktop / f'requirements-{target}.hashes.lock'
    raw = lock.read_bytes()
    pins = lines((desktop / 'requirements-macos.lock').read_bytes())
    if (not pins or any(not re.fullmatch(PIN, pin) for pin in pins)
            or len(set(pins)) != len(pins)):
        raise RuntimeError('Invalid shared desktop pins.')
    expected, locked_pins, names = {}, set(), set()
    for line in lines(raw):
        match = HASHED.fullmatch(line)
        if not match:
            raise RuntimeError(f'Invalid SHA-256 wheel lock entry: {line}')
        pin, digest, filename = match.groups()
        name = re.sub(r'[-_.]+', '_', pin.split('==')[0]).lower()
        if name in names or filename in expected:
            raise RuntimeError(f'Duplicate wheel lock entry: {pin}')
        if filename.split('-')[0].lower() != name:
            raise RuntimeError(f'Wheel filename does not match pin: {pin}')
        names.add(name)
        locked_pins.add(pin)
        expected[filename] = digest
    if locked_pins != set(pins):
        raise RuntimeError(f'Hash lock does not match shared pins: {target}')
    return lock, hashlib.sha256(raw).hexdigest(), expected


def is_link(path):
    return path.is_symlink() or path.is_junction()


def verify_wheelhouse(folder, expected):
    """Verify the exact file set, including cache hits; no extras or links."""
    if is_link(folder) or not folder.is_dir():
        raise RuntimeError(f'Invalid wheel cache directory: {folder}')
    entries = {path.name: path for path in folder.iterdir()}
    if entries.keys() != expected.keys():
        missing, extra = expected.keys() - entries.keys(), entries.keys() - expected.keys()
        raise RuntimeError(f'Wheel cache contents mismatch: missing={sorted(missing)}, extra={sorted(extra)}')
    verified = {}
    for name, digest in sorted(expected.items()):
        path = entries[name]
        if is_link(path) or not path.is_file():
            raise RuntimeError(f'Invalid wheel cache entry: {path}')
        actual = sha256(path)
        if actual != digest:
            raise RuntimeError(f'Wheel SHA-256 mismatch: {path}')
        verified[name] = actual
    return verified


def pip_environment(env):
    # Neither pip.conf/pip.ini nor inherited PIP_* options may inject an index,
    # find-links, --no-require-hashes, or an alternative installation target.
    result = {key: value for key, value in env.items()
              if not key.upper().startswith('PIP_')}
    result['PIP_CONFIG_FILE'] = os.devnull
    return result


def install(python, cache, target, run, env, *, desktop=DESKTOP):
    """Download only on a cache miss; verify again before every offline install."""
    lock, fingerprint, expected = load_lock(desktop, target)
    parent = cache / 'wheels-v2' / target
    parent.mkdir(parents=True, exist_ok=True)
    wheels = parent / fingerprint
    env = pip_environment(env)
    pip = (python, '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check')
    strict = ('--require-hashes', '--only-binary=:all:', '--no-cache-dir')
    if not wheels.exists() and not is_link(wheels):
        # Download into an empty staging folder on the same filesystem. A
        # failed/partial download must never become an apparently valid cache.
        with tempfile.TemporaryDirectory(prefix='download-', dir=parent) as temporary:
            staged = Path(temporary) / 'wheels'
            staged.mkdir()
            run(*pip, 'download', *strict, '--no-deps',
                '--index-url', 'https://pypi.org/simple',
                '--platform', PLATFORMS[target], '--python-version', '3.12',
                '--implementation', 'cp', '--abi', 'cp312',
                '--dest', staged, '-r', lock, env=env)
            verify_wheelhouse(staged, expected)
            staged.rename(wheels)
    # Reject corrupt/partial caches rather than silently reauthorizing them.
    # pip independently checks the locked hashes again while installing, so
    # even a wheel changed after this preflight is rejected.
    verified = verify_wheelhouse(wheels, expected)
    run(*pip, 'install', *strict, '--no-index', '--find-links', wheels,
        '--ignore-installed', '-r', lock, env=env)
    run(*pip, 'check', env=env)
    return {'wheels': verified, 'wheel_lock': {
        'target': target, 'file': lock.name, 'sha256': fingerprint,
    }}
