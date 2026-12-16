"""Offline packaging contracts; no real package downloads, signing or CI."""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import venv
import zipfile

import wheel_lock


class WheelLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.desktop = self.root / 'desktop'
        self.desktop.mkdir()
        self.cache = self.root / 'cache'
        self.target = 'windows-x64'
        self.pin = 'demo==1.0'
        self.filename = 'demo-1.0-py3-none-any.whl'
        self.payload = b'fixture wheel bytes, not a production checksum'
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.base = self.desktop / 'requirements-macos.lock'
        self.base.write_text(self.pin + '\n', encoding='utf-8')
        self.lock = self.desktop / f'requirements-{self.target}.hashes.lock'
        self.write_lock()
        self.run = Mock(side_effect=self.fake_run)

    def write_lock(self):
        self.lock.write_text(f'{self.pin} --hash=sha256:{self.digest} # {self.filename}\n',
                             encoding='utf-8')

    def fake_run(self, *args, **kwargs):
        if 'download' in args:
            dest = args[args.index('--dest') + 1]
            (dest / self.filename).write_bytes(self.payload)

    def execute(self):
        return wheel_lock.install(Path(sys.executable), self.cache, self.target, self.run,
                                  {'PIP_EXTRA_INDEX_URL': 'https://example.invalid',
                                   'PIP_NO_REQUIRE_HASHES': '1', 'PYTHONUTF8': '1'},
                                  desktop=self.desktop)

    def cache_directory(self):
        return self.cache / 'wheels-v2' / self.target / wheel_lock.sha256(self.lock)

    def test_all_repo_locks_match_shared_pins(self):
        for target in wheel_lock.PLATFORMS:
            with self.subTest(target=target):
                lock, fingerprint, wheels = wheel_lock.load_lock(wheel_lock.DESKTOP, target)
                self.assertEqual(fingerprint, wheel_lock.sha256(lock))
                self.assertTrue(wheels)
                self.assertTrue(all(name.endswith('.whl') for name in wheels))

    def test_download_install_and_check_contract(self):
        evidence = self.execute()
        download, install, check = self.run.call_args_list
        for call in (download, install):
            self.assertIn('--require-hashes', call.args)
            self.assertIn('--only-binary=:all:', call.args)
            self.assertIn('--no-cache-dir', call.args)
            self.assertIn('--isolated', call.args)
            self.assertEqual(call.kwargs['env']['PIP_CONFIG_FILE'], os.devnull)
            self.assertNotIn('PIP_EXTRA_INDEX_URL', call.kwargs['env'])
            self.assertNotIn('PIP_NO_REQUIRE_HASHES', call.kwargs['env'])
        self.assertIn('--platform', download.args)
        self.assertIn('win_amd64', download.args)
        self.assertIn('--no-deps', download.args)
        self.assertIn('--no-index', install.args)
        self.assertIn('--ignore-installed', install.args)
        self.assertNotIn('--no-deps', install.args)
        self.assertIn('check', check.args)
        self.assertEqual(evidence['wheels'], {self.filename: self.digest})
        self.assertEqual(evidence['wheel_lock']['sha256'], wheel_lock.sha256(self.lock))

    def test_cache_hit_never_downloads(self):
        first = self.execute()
        self.run.reset_mock()
        self.assertEqual(self.execute(), first)
        self.assertEqual(len(self.run.call_args_list), 2)
        self.assertIn('install', self.run.call_args_list[0].args)

    def test_legacy_unverified_cache_is_not_used(self):
        legacy = self.cache / 'wheels'
        legacy.mkdir(parents=True)
        (legacy / self.filename).write_bytes(b'old unverified data')
        evidence = self.execute()
        self.assertIn('download', self.run.call_args_list[0].args)
        self.assertEqual(evidence['wheels'][self.filename], self.digest)
        self.assertEqual((legacy / self.filename).read_bytes(), b'old unverified data')

    def test_corrupted_cache_aborts_before_pip(self):
        self.execute()
        (self.cache_directory() / self.filename).write_bytes(b'tampered')
        self.run.reset_mock()
        with self.assertRaisesRegex(RuntimeError, 'SHA-256 mismatch'):
            self.execute()
        self.run.assert_not_called()

    def test_partial_cache_aborts_before_pip(self):
        self.execute()
        (self.cache_directory() / self.filename).unlink()
        self.run.reset_mock()
        with self.assertRaisesRegex(RuntimeError, 'contents mismatch'):
            self.execute()
        self.run.assert_not_called()

    def test_foreign_wheel_aborts_before_pip(self):
        self.execute()
        (self.cache_directory() / 'other-1.0-py3-none-any.whl').touch()
        self.run.reset_mock()
        with self.assertRaisesRegex(RuntimeError, 'contents mismatch'):
            self.execute()
        self.run.assert_not_called()

    def test_symlink_cache_entry_rejected(self):
        self.execute()
        cached = self.cache_directory() / self.filename
        original = self.root / self.filename
        cached.rename(original)
        try:
            cached.symlink_to(original)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'Cannot create symlinks on this host: {exc}')
        self.run.reset_mock()
        with self.assertRaisesRegex(RuntimeError, 'Invalid wheel cache entry'):
            self.execute()
        self.run.assert_not_called()

    def test_downloaded_bad_hash_never_publishes_or_installs(self):
        self.digest = '0' * 64  # Deliberately incorrect test fixture only.
        self.write_lock()
        with self.assertRaisesRegex(RuntimeError, 'SHA-256 mismatch'):
            self.execute()
        self.assertFalse(self.cache_directory().exists())
        self.assertEqual(len(self.run.call_args_list), 1)

    def test_interrupted_download_never_publishes_or_installs(self):
        self.run.side_effect = subprocess.CalledProcessError(1, 'pip')
        with self.assertRaises(subprocess.CalledProcessError):
            self.execute()
        self.assertFalse(self.cache_directory().exists())
        self.assertEqual(len(self.run.call_args_list), 1)

    def test_lock_missing_hash_or_version_drift_fails_before_pip(self):
        self.lock.write_text(self.pin + '\n', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'Invalid SHA-256'):
            self.execute()
        self.write_lock()
        self.base.write_text('demo==2.0\n', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'does not match shared pins'):
            self.execute()
        self.run.assert_not_called()

    def test_lock_fingerprint_changes_cache_namespace(self):
        self.execute()
        original = self.cache_directory()
        with self.lock.open('a', encoding='utf-8') as stream:
            stream.write('# reviewed new lock revision\n')
        self.run.reset_mock()
        self.execute()
        self.assertNotEqual(original, self.cache_directory())
        self.assertIn('download', self.run.call_args_list[0].args)

    def test_target_selects_distinct_locks_and_platforms(self):
        for target, platform_id in wheel_lock.PLATFORMS.items():
            with self.subTest(target=target):
                self.target = target
                self.lock = self.desktop / f'requirements-{target}.hashes.lock'
                self.write_lock()
                self.run.reset_mock()
                evidence = self.execute()
                self.assertIn(platform_id, self.run.call_args_list[0].args)
                self.assertEqual(target, evidence['wheel_lock']['target'])
                self.assertEqual(target, self.cache_directory().parent.name)

    def test_builders_use_same_helper(self):
        for script in ('build-windows.py', 'build-macos.py'):
            with self.subTest(script=script):
                spec = importlib.util.spec_from_file_location('builder_test', wheel_lock.DESKTOP / script)
                builder = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(builder)
                helper = builder.shared.wheel_lock if script.startswith('build-windows') else builder.wheel_lock
                self.assertEqual(Path(helper.__file__), Path(wheel_lock.__file__))

    def test_real_pip_offline_accepts_locked_wheel_and_rejects_unlocked_dependency(self):
        # A minimal local wheel exercises real pip, not only subprocess mocks.
        # A venv isolates installation from the host and needs no network.
        self.filename = 'demo-1.0-py3-none-any.whl'
        wheel = self.root / self.filename
        def create_wheel(requires=''):
            with zipfile.ZipFile(wheel, 'w') as archive:
                archive.writestr('demo.py', 'VALUE = 42\n')
                archive.writestr('demo-1.0.dist-info/METADATA',
                                 'Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n' + requires + '\n')
                archive.writestr('demo-1.0.dist-info/WHEEL',
                                 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
                archive.writestr('demo-1.0.dist-info/RECORD', '')
            self.digest = wheel_lock.sha256(wheel)
            self.write_lock()
            folder = self.cache_directory()
            folder.mkdir(parents=True)
            shutil.copy2(wheel, folder / self.filename)
        environment = self.root / 'venv'
        venv.EnvBuilder(with_pip=True).create(environment)
        python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        def run(*args, **kwargs):
            self.assertNotIn('download', args)
            return subprocess.run(list(map(str, args)), check=True, capture_output=True, text=True, **kwargs)
        create_wheel()
        wheel_lock.install(python, self.cache, self.target, run, os.environ, desktop=self.desktop)
        result = subprocess.check_output([str(python), '-I', '-c', 'import demo; print(demo.VALUE)'], text=True)
        self.assertEqual('42', result.strip())
        # Simulate tampering after our preflight. pip must still reject it,
        # even though the same version has already been installed.
        cached = self.cache_directory() / self.filename
        verified = {self.filename: self.digest}
        with cached.open('ab') as stream:
            stream.write(b'changed after preflight')
        with patch.object(wheel_lock, 'verify_wheelhouse', return_value=verified):
            with self.assertRaises(subprocess.CalledProcessError) as error:
                wheel_lock.install(python, self.cache, self.target, run, os.environ, desktop=self.desktop)
            self.assertIn('HASHES', error.exception.stderr.upper())
        create_wheel('Requires-Dist: unlocked-dependency==1.0\n')
        with self.assertRaises(subprocess.CalledProcessError):
            wheel_lock.install(python, self.cache, self.target, run, os.environ, desktop=self.desktop)


if __name__ == '__main__':
    unittest.main()
