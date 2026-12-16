"""Offline Authenticode contract tests. No Windows SDK, certificate or network."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import windows_signing as signing

PIN = 'A' * 40
VALID = {
    'status': 'Valid', 'signature_type': 'Authenticode',
    'signer_subject': 'CN=Mock publisher', 'signer_issuer': 'CN=Mock CA',
    'signer_thumbprint': PIN, 'timestamp_subject': 'CN=Mock TSA',
    'timestamp_thumbprint': 'B' * 40,
}
UNSIGNED = {'status': 'NotSigned', 'signature_type': 'None'}


class SigningPolicy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.exe = Path(self.tmp.name) / 'Mock app có dấu.exe'
        self.exe.write_bytes(b'pretend signed installer')
        env = patch.dict(signing.os.environ, {signing.THUMBPRINT_ENV: PIN}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def mock_verify(self, evidence, lane):
        with patch.object(signing, 'authenticode', return_value=evidence), \
                patch.object(signing, 'signtool', return_value='signtool.exe'), \
                patch.object(signing, 'checked', return_value='verified') as checked:
            result = signing.verify(self.exe, lane)
        return result, checked

    def test_preview_unsigned(self):
        result, checked = self.mock_verify(UNSIGNED, 'preview')
        self.assertFalse(result['timestamp_verified'])
        checked.assert_not_called()

    def test_preview_signed_or_invalid_rejected(self):
        for state in ('Valid', 'HashMismatch', 'NotTrusted', 'UnknownError', None):
            with self.subTest(state=state), self.assertRaises(RuntimeError):
                self.mock_verify({'status': state}, 'preview')

    def test_powershell_uses_literal_path_environment_and_json(self):
        with patch.object(signing.shutil, 'which', return_value='pwsh'), \
                patch.object(signing, 'checked', return_value=json.dumps(VALID)) as command:
            self.assertEqual(signing.authenticode(self.exe), VALID)
            args, kwargs = command.call_args
            self.assertIn('-LiteralPath $env:FRAMEWEAVER_VERIFY_PATH', args[0][-1])
            self.assertNotIn(str(self.exe), args[0][-1])
            self.assertEqual(kwargs['env']['FRAMEWEAVER_VERIFY_PATH'], str(self.exe.resolve()))

    def test_malformed_powershell_output_fails(self):
        for output in ('not json', '[]', 'null'):
            with self.subTest(output=output), patch.object(signing.shutil, 'which', return_value='pwsh'), \
                    patch.object(signing, 'checked', return_value=output):
                with self.assertRaisesRegex(RuntimeError, 'Invalid PowerShell'):
                    signing.authenticode(self.exe)

    def test_beta_valid_pinned_and_timestamped(self):
        result, checked = self.mock_verify(VALID, 'beta')
        self.assertEqual(result['sha256'], signing.sha256(self.exe))
        self.assertTrue(result['timestamp_verified'])
        checked.assert_called_once_with(['signtool.exe', 'verify', '/pa', '/all', '/tw', '/v', str(self.exe.resolve())])

    def test_beta_bad_statuses(self):
        for state in ('NotSigned', 'HashMismatch', 'NotTrusted', 'UnknownError', None):
            with self.subTest(state=state), self.assertRaises(RuntimeError):
                self.mock_verify({**VALID, 'status': state}, 'beta')

    def test_beta_wrong_signer(self):
        with self.assertRaisesRegex(RuntimeError, 'approved certificate'):
            self.mock_verify({**VALID, 'signer_thumbprint': 'C'*40}, 'beta')

    def test_beta_missing_timestamp(self):
        for field in ('timestamp_subject', 'timestamp_thumbprint'):
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, 'timestamp'):
                self.mock_verify({**VALID, field: None}, 'beta')

    def test_beta_catalog_not_accepted(self):
        with self.assertRaisesRegex(RuntimeError, 'embedded'):
            self.mock_verify({**VALID, 'signature_type': 'Catalog'}, 'beta')

    def test_beta_self_issued_not_accepted(self):
        with self.assertRaisesRegex(RuntimeError, 'Self-issued'):
            self.mock_verify({**VALID, 'signer_issuer': VALID['signer_subject']}, 'beta')

    def test_missing_or_malformed_pin(self):
        for value in ('', 'wrong', 'A'*39, 'G'*40):
            with self.subTest(value=value), patch.dict(signing.os.environ, {signing.THUMBPRINT_ENV: value}):
                with self.assertRaisesRegex(RuntimeError, 'thumbprint'):
                    self.mock_verify(VALID, 'beta')

    def test_signtool_error_and_warning_fatal(self):
        for code in (1, 2):
            with self.subTest(code=code), patch.object(signing.subprocess, 'run',
                    return_value=subprocess.CompletedProcess(['signtool.exe'], code, 'warning', '')):
                with self.assertRaisesRegex(RuntimeError, f'exit {code}'):
                    signing.checked(['signtool.exe', 'verify'])

    def test_signtool_failure_propagates_from_verify(self):
        with patch.object(signing, 'authenticode', return_value=VALID), \
                patch.object(signing, 'signtool', return_value='signtool.exe'), \
                patch.object(signing, 'checked', side_effect=RuntimeError('timestamp warning')):
            with self.assertRaisesRegex(RuntimeError, 'timestamp warning'):
                signing.verify(self.exe, 'beta')

    def test_changed_during_verification(self):
        def tamper(*args, **kwargs):
            self.exe.write_bytes(b'tampered')
            return 'verified'
        with patch.object(signing, 'authenticode', return_value=VALID), \
                patch.object(signing, 'signtool', return_value='signtool.exe'), \
                patch.object(signing, 'checked', side_effect=tamper):
            with self.assertRaisesRegex(RuntimeError, 'changed during'):
                signing.verify(self.exe, 'beta')

    def test_sign_command_sha256_rfc3161_then_verify(self):
        env = {'FRAMEWEAVER_SIGNING_APPROVED': '1'}
        with patch.dict(signing.os.environ, env), patch.object(signing.os, 'name', 'nt'), \
                patch.object(signing, 'signtool', return_value='signtool.exe'), \
                patch.object(signing, 'checked') as command, \
                patch.object(signing, 'verify', return_value=VALID) as verify:
            # Do not construct pathlib.Path under mocked os.name on Linux.
            with patch.object(signing, 'Path', return_value=self.exe):
                signing.sign_beta(self.exe)
        command.assert_called_once_with(['signtool.exe', 'sign', '/s', 'My', '/sha1', PIN,
            '/fd', 'SHA256', '/tr', signing.TIMESTAMP_URL, '/td', 'SHA256', str(self.exe.resolve())])
        verify.assert_called_once_with(self.exe, 'beta')

    def test_no_approval_or_ci_never_signs(self):
        for env in ({}, {'FRAMEWEAVER_SIGNING_APPROVED':'1', 'GITHUB_ACTIONS':'true'}):
            with self.subTest(env=env), patch.dict(signing.os.environ, env, clear=True), \
                    patch.object(signing.os, 'name', 'nt'), patch.object(signing, 'checked') as cmd:
                with self.assertRaisesRegex(RuntimeError, 'approval'):
                    signing.sign_beta(self.exe)
                cmd.assert_not_called()

    def test_channel_paths_and_installers_are_separate(self):
        self.assertNotEqual(signing.channel_paths('preview'), signing.channel_paths('beta'))
        release = self.exe.parent
        beta = release/'FrameWeaver-v-Windows-x64-beta-Setup.exe'
        beta.touch()
        self.assertEqual(signing.installer_path(release, 'beta'), beta)
        with self.assertRaises(RuntimeError):
            signing.installer_path(release, 'preview')
        (release/'FrameWeaver-v-Windows-x64-Setup.exe').touch()
        with self.assertRaises(RuntimeError):
            signing.installer_path(release, 'beta')


class FinalizePolicy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.build, self.release, self.cache = (root/'build', root/'release', root/'cache')
        for folder in (self.build, self.release, self.cache):
            folder.mkdir()
        spec = importlib.util.spec_from_file_location('builder', signing.DESKTOP/'build-windows.py')
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        self.builder = builder
        self.commit = 'c'*40
        for name, value in (('CACHE', self.cache), ('MEDIA_SOURCES', [('source.tar', 'https://example.invalid/source', 'd'*64)])):
            mock = patch.object(builder, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        (self.cache/'source.tar').write_bytes(b'mock source')
        for mock in (patch.object(builder.signing, 'channel_paths', return_value=(self.build,self.release)),
                     patch.dict(signing.os.environ, {signing.THUMBPRINT_ENV: PIN})):
            mock.start()
            self.addCleanup(mock.stop)
        self.app = self.build/'FrameWeaver/FrameWeaver.exe'
        self.app.parent.mkdir()
        self.app.write_bytes(b'mock app')
        self.stage = self.app.parent/'resources/runtime/BUILD-MANIFEST.json'
        self.stage.parent.mkdir(parents=True)
        self.report_path = self.release/'VERIFICATION-WINDOWS.json'

    def setup_lane(self, lane):
        suffix = '-beta' if lane == 'beta' else ''
        self.installer = self.release/f'FrameWeaver-v-Windows-x64{suffix}-Setup.exe'
        self.installer.write_bytes(b'after-signing bytes')
        self.stage.write_text(json.dumps({'channel':lane, 'signing_stage':'prepackaging',
                                         'source_commit':self.commit}))
        def evidence(file, channel):
            return {**(VALID if channel=='beta' else UNSIGNED), 'sha256': signing.sha256(file),
                    'timestamp_verified': channel=='beta'}
        self.verify = patch.object(self.builder.signing, 'verify', side_effect=evidence)
        self.verify.start()
        self.addCleanup(self.verify.stop)
        self.report = dict(channel=lane, signed=lane=='beta', source_commit=self.commit,
            installer_sha256=signing.sha256(self.installer), installer_authenticode=evidence(self.installer,lane),
            installed_app_startup=True, unicode_paths=True, app_crash_cleanup=True,
            muse_fresh_install=True, muse_autostart_without_reinstall=True,
            data_preserved_on_uninstall=True)
        if lane=='beta':
            self.report.update(installed_app_authenticode=evidence(self.app,lane),
                               uninstaller_authenticode={**evidence(self.app,lane),'sha256':'f'*64})
        self.save_report()

    def save_report(self):
        self.report_path.write_text(json.dumps(self.report))

    def assert_success(self, lane):
        self.setup_lane(lane)
        self.builder.finalize(lane)
        manifest_path = next(self.release.glob('*-manifest.json'))
        manifest = json.loads(manifest_path.read_text())
        self.assertIs(manifest['signed'], lane=='beta')
        self.assertEqual(manifest['authenticode_status'], 'Valid' if lane=='beta' else 'NotSigned')
        self.assertEqual(manifest['files'][self.installer.name]['sha256'], signing.sha256(self.installer))
        checksums = dict(line.split('  ',1)[::-1] for line in (self.release/'SHA256SUMS-WINDOWS.txt').read_text().splitlines())
        for filename,digest in checksums.items():
            self.assertEqual(signing.sha256(self.release/filename), digest)
        self.assertIn(manifest_path.name, checksums)

    def test_preview_finalize_and_hashes(self):
        self.assert_success('preview')

    def test_beta_finalize_and_hashes(self):
        self.assert_success('beta')

    def test_reject_post_smoke_mutation_and_remove_stale_outputs(self):
        self.setup_lane('beta')
        self.builder.finalize('beta')
        self.installer.write_bytes(b'changed after smoke')
        with self.assertRaisesRegex(RuntimeError, 'stale or mismatched'):
            self.builder.finalize('beta')
        self.assertFalse(list(self.release.glob('*-manifest.json')))
        self.assertFalse((self.release/'SHA256SUMS-WINDOWS.txt').exists())

    def test_reject_wrong_report_channel(self):
        self.setup_lane('beta')
        self.report['channel']='preview'
        self.save_report()
        with self.assertRaisesRegex(RuntimeError, 'stale or mismatched'):
            self.builder.finalize('beta')

    def test_reject_wrong_commit(self):
        self.setup_lane('beta')
        self.report['source_commit']='e'*40
        self.save_report()
        with self.assertRaisesRegex(RuntimeError, 'stale or mismatched'):
            self.builder.finalize('beta')

    def test_reject_failed_smoke(self):
        self.setup_lane('preview')
        self.report['app_crash_cleanup']=False
        self.save_report()
        with self.assertRaisesRegex(RuntimeError, 'did not pass'):
            self.builder.finalize('preview')

    def test_reject_missing_uninstaller_evidence(self):
        self.setup_lane('beta')
        del self.report['uninstaller_authenticode']
        self.save_report()
        with self.assertRaisesRegex(RuntimeError, 'uninstaller_authenticode'):
            self.builder.finalize('beta')

    def test_reject_changed_staged_app(self):
        self.setup_lane('beta')
        self.app.write_bytes(b'wrong app')
        with self.assertRaisesRegex(RuntimeError, 'staged application'):
            self.builder.finalize('beta')


class PackagePolicy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.build = self.root/'build'
        self.release = self.root/'release'
        self.release.mkdir()
        self.app = self.build/'FrameWeaver'
        self.stage = self.app/'resources/runtime/BUILD-MANIFEST.json'
        self.stage.parent.mkdir(parents=True)
        self.module = self.root/'node_modules/electron-builder'
        self.module.mkdir(parents=True)
        (self.module/'cli.js').write_text('// mock')
        self.metadata = self.module/'package.json'
        self.metadata.write_text(json.dumps({'version':'26.17.0','bin':{'electron-builder':'cli.js'}}))
        spec = importlib.util.spec_from_file_location('packager', signing.DESKTOP/'package-windows.py')
        self.packager = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.packager)
        env = {'CSC_LINK':'fake secret','WIN_CSC_KEY_PASSWORD':'fake secret',
               'FRAMEWEAVER_SIGNING_APPROVED':'1',signing.THUMBPRINT_ENV:PIN}
        for mock in (patch.object(self.packager,'DESKTOP',self.root),
                     patch.object(self.packager,'os',SimpleNamespace(name='nt',environ=env)),
                     patch.object(self.packager,'channel_paths',return_value=(self.build,self.release)),
                     patch.object(self.packager,'checkout_commit',return_value='c'*40),
                     patch.object(self.packager.shutil,'which',return_value='node.exe'),
                     patch.object(self.packager,'installer_path',return_value=self.release/'mock.exe'),
                     patch.object(self.packager,'verify'), patch.object(self.packager,'sign_beta'),
                     patch.object(self.packager,'expected_thumbprint',return_value=PIN),
                     patch.object(self.packager,'require_signing_approval'),
                     patch.object(self.packager.subprocess,'run')):
            mock.start()
            self.addCleanup(mock.stop)

    def lane(self, channel):
        self.stage.write_text(json.dumps({'channel':channel,'source_commit':'c'*40}))

    def test_preview_never_signs_and_removes_signing_env(self):
        self.lane('preview')
        self.packager.package('preview')
        self.packager.sign_beta.assert_not_called()
        args, kwargs = self.packager.subprocess.run.call_args
        self.assertIn('electron-builder.windows.json',args[0])
        self.assertEqual(args[0][-2:], ['--publish','never'])
        self.assertEqual(kwargs['env']['CSC_IDENTITY_AUTO_DISCOVERY'],'false')
        for key in ('CSC_LINK','WIN_CSC_KEY_PASSWORD','FRAMEWEAVER_SIGNING_APPROVED',signing.THUMBPRINT_ENV):
            self.assertNotIn(key,kwargs['env'])

    def test_beta_prepackaged_app_signs_and_correct_config_selected(self):
        self.lane('beta')
        self.packager.package('beta')
        self.packager.require_signing_approval.assert_called_once()
        self.packager.sign_beta.assert_called_once_with(self.app/'FrameWeaver.exe')
        args, kwargs = self.packager.subprocess.run.call_args
        self.assertIn('electron-builder.windows.beta.json',args[0])
        self.assertEqual(args[0][-2:], ['--publish','never'])
        self.assertNotIn('CSC_LINK',kwargs['env'])
        self.packager.verify.assert_called_once_with(self.release/'mock.exe','beta')

    def test_beta_missing_approval_never_signs_or_packages(self):
        self.lane('beta')
        self.packager.require_signing_approval.side_effect=RuntimeError('approval required')
        with self.assertRaisesRegex(RuntimeError,'approval'):
            self.packager.package('beta')
        self.packager.sign_beta.assert_not_called()
        self.packager.subprocess.run.assert_not_called()

    def test_beta_wrong_checkout_never_signs_or_packages(self):
        self.lane('beta')
        self.packager.checkout_commit.return_value='d'*40
        with self.assertRaisesRegex(RuntimeError,'checkout'):
            self.packager.package('beta')
        self.packager.sign_beta.assert_not_called()
        self.packager.subprocess.run.assert_not_called()


class ConfigurationPolicy(unittest.TestCase):
    def test_config_and_ci_lanes(self):
        preview = json.loads((signing.DESKTOP/'electron-builder.windows.json').read_text())
        beta = json.loads((signing.DESKTOP/'electron-builder.windows.beta.json').read_text())
        self.assertIs(preview['win']['forceCodeSigning'], False)
        self.assertIs(beta['win']['forceCodeSigning'], True)
        self.assertEqual(beta['win']['signtoolOptions']['signingHashAlgorithms'], ['sha256'])
        self.assertEqual(preview['nsis'], beta['nsis'])
        self.assertNotEqual(preview['directories']['output'], beta['directories']['output'])
        self.assertNotEqual(preview['artifactName'], beta['artifactName'])
        workflow = (signing.ROOT/'.github/workflows/windows-desktop.yml').read_text()
        self.assertIn('CSC_IDENTITY_AUTO_DISCOVERY: \'false\'', workflow)
        self.assertNotIn('--channel beta', workflow)
        self.assertNotIn('secrets.', workflow)
        self.assertIn('--publish', (signing.DESKTOP/'package-windows.py').read_text())


if __name__ == '__main__':
    unittest.main()
