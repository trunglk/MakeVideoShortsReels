# FrameWeaver · Windows x64

Windows 10/11 x64. The installer includes Electron, CPython 3.12, FFmpeg/ffprobe
with static x264/zlib, and bundled Vietnamese/CJK fonts. Large inference models and
provider accounts are separate. Two distribution lanes are supported:
**preview** (unsigned installer; no publisher identity claimed) and **beta**
(valid embedded Authenticode signature, approved publisher and timestamp required).
A version string containing "beta" does not make an unsigned preview a signed beta.
Read the external manifest and verification report, not the version string alone.
Signed beta may still trigger SmartScreen reputation warnings.

Install `FrameWeaver-…-Windows-x64-Setup.exe` for the current user, then open
FrameWeaver from Start/Desktop. No developer environment is required to open it.
App data stays in `%APPDATA%\FrameWeaver`; uninstall does not remove that data.
Close the older app before upgrading; source and desktop share ports 8100/9222.

For Google Flow, use Application → Install Google Flow extension, then Chrome →
chrome://extensions → Developer mode → Load unpacked. Keep a signed-in Flow tab
open and check the connection in Settings. Muse uses its own optional gateway:
Settings → Muse → Install/start, then connect your Muse session once. ChatGPT
component installation is also available in Settings. No account/credits included.

The Windows build uses the same production dashboard and application snapshot as
the Mac edition, with platform-specific process cancellation, Python executable,
and desktop shutdown handling. Model storage can be changed individually.
Relocating the output library through symlinks may require Developer Mode or
Windows symlink privileges; failed link creation leaves the source intact.
Whisper/TTS/ProPainter inference environments need separate installation and
hardware testing. Do not reuse macOS virtual environments or absolute paths.

## Build

Use a Windows x64 runner with Python 3.12, Node, NSIS packaging tools, and MSYS2
UCRT64 (`gcc`, `make`, `pkgconf`, `nasm`). All runtime archives and FFmpeg/x264
sources are checksum-pinned. The existing `requirements-macos.lock` is shared
for core desktop Python packages; native wheels resolve for the Windows target.

1. `python desktop/build-windows.py --prepare`
2. In UCRT64: `bash desktop/media-windows.sh`
3. Build the production dashboard, or supply the reviewed frozen dashboard via
   `python desktop/build-windows.py --web-dir desktop/web`.
4. In `desktop`: `npm install --no-save --package-lock=false --ignore-scripts electron-builder@26.17.0`.
5. From the repository root: `python desktop/package-windows.py --channel preview`.
6. `python desktop/smoke-windows.py --channel preview` verifies the installed app with empty test data,
   then `python desktop/build-windows.py --finalize --channel preview` writes checksums and manifests.
   The default channel remains preview for compatibility. Output: `release/windows-x64`.
   Do not share a failed or partially finalized package.

## Beta signing — explicit approval required

Beta output is isolated in `release/windows-x64-beta`; the staged app is in
`desktop/build-windows-beta`. Nothing in the existing GitHub preview workflow
can use the beta signing key. There is no automated publication or beta signing CI.
The proposed initial provider interface is Microsoft SignTool with an approved
publicly trusted code signing certificate in CurrentUser\My whose private key
is held by a hardware token/HSM or supported Windows CSP/KSP. Do not export a
private key to PFX, add a certificate to trusted roots to make a test pass, or
put credentials, PINs, OTPs or tokens in Git, logs, or CI secrets.

Only **after** review/approval of the source commit, publisher certificate and
real-key access, use a dedicated Windows x64 signing workstation (not a shared
runner; no personal data). Prepare pinned runtime/media dependencies as above,
install the pinned electron-builder, then run from the repository root:

```powershell
# Public certificate identifier only (40 hex digits from the approved certificate).
$env:FRAMEWEAVER_SIGNER_THUMBPRINT = '<approved thumbprint>'
# Absolute path to the installed Windows SDK, not a downloaded unsigned tool.
$env:FRAMEWEAVER_SIGNTOOL = '<absolute sdk path>\signtool.exe'
# Set ONLY for the approved signing session, not globally or in GitHub.
$env:FRAMEWEAVER_SIGNING_APPROVED = '1'
try {
    python desktop/build-windows.py --channel beta --web-dir desktop/web
    if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
    python desktop/package-windows.py --channel beta
    if ($LASTEXITCODE -ne 0) { throw 'Package/sign failed' }
} finally {
    Remove-Item Env:FRAMEWEAVER_SIGNING_APPROVED -ErrorAction SilentlyContinue
}
# Do not need the private key for the following; disconnect the token first.
python desktop/smoke-windows.py --channel beta
if ($LASTEXITCODE -ne 0) { throw 'Smoke failed' }
python desktop/build-windows.py --finalize --channel beta
if ($LASTEXITCODE -ne 0) { throw 'Finalize failed' }
```

Use a clean reviewed checkout; do not run multiple builds/signers concurrently.
SignTool selects the exact approved certificate thumbprint (SHA-1 is the public
store lookup identifier; file and timestamp digests are SHA-256). It signs the
prepackaged FrameWeaver.exe and the electron-builder v26 custom hook signs the
NSIS uninstaller/installer **in place**. All three must verify with the pinned
signer, timestamp certificate, and SignTool Authenticode verification
(`verify /pa /all /tw /v`, exit 0 only). No private keys appear in the manifest.
The manifest embedded in the runtime is prepackaging provenance, not a final
signature attestation. The external final manifest and checksums are written
only after smoke and signature checks bind to the exact post-signing bytes.
Do not modify installer bytes after signing/smoke. Any change requires
rebuilding/re-signing/retesting, then regenerating the external files.

For beta acceptance, on an independent clean Windows 10/11 x64 VM with standard
Microsoft trust roots, current revocation data and network access, verify the
final installer, installed FrameWeaver.exe and uninstaller (before uninstall).
Use `python desktop/windows_signing.py verify-beta <path>` with the approved
public thumbprint and SDK tool path; compare installer SHA-256 with the
manifest and SHA256SUMS-WINDOWS.txt. Retain the SignTool verification transcript
and check the expected CA, publisher and timestamp in the Windows UI.
No private key is needed on the verification VM. Do not import a private
trust root. The local certificate store alone does not prove public trust.
Third-party runtime binaries retain their upstream signatures or unsigned
status; this gate covers first-party launch/installation executables, not
every bundled DLL/PYD/EXE. Review those separately for reputation and policy.
Passing the gate is not proof of clean-machine acceptance, SmartScreen
reputation or absence of malware. Release still needs separate approval.

Cloud signing services with rotating certificates, remote signing APIs or
additional hardware middleware require a reviewed provider-specific signer
and publisher-pinning policy; do not bypass the checks or enable secret-bearing
CI before that integration and approval. The 45 backend test failures are
independent from this signing policy.

Distribute corresponding FFmpeg/x264 sources, build instructions, notices,
manifest and verification report alongside the installer. Build/test execution
on a GitHub Windows runner is not a physical end-user PC or a GPU/model-quality
test. Read `VERIFICATION-WINDOWS.json` for the actual checked scope.
