// electron-builder 26: sign the generated NSIS uninstaller and installer in place.
// The Python policy performs signing AND independent verification.
const { spawnSync } = require('node:child_process');
const path = require('node:path');

async function sign(configuration) {
  if (process.platform !== 'win32' || process.env.FRAMEWEAVER_SIGNING_APPROVED !== '1'
      || process.env.GITHUB_ACTIONS === 'true' || configuration.hash !== 'sha256'
      || configuration.isNest || !configuration.path || !process.env.FRAMEWEAVER_SIGNING_PYTHON) {
    throw new Error('Unexpected or unapproved beta signing invocation.');
  }
  const result = spawnSync(process.env.FRAMEWEAVER_SIGNING_PYTHON,
    [path.join(__dirname, 'windows_signing.py'), 'sign-beta', path.resolve(configuration.path)],
    { stdio: 'inherit', shell: false });
  if (result.error || result.status !== 0) {
    throw new Error('FrameWeaver beta signing or verification failed.');
  }
}
module.exports = sign;
module.exports.sign = sign;
module.exports.default = sign;
