# Desktop Python wheel integrity

The bundled CPython 3.12 runtime uses a reviewed, target-specific wheel lock:

| Target | Lock | pip platform |
| --- | --- | --- |
| Windows x64 | requirements-windows-x64.hashes.lock | win_amd64 |
| macOS Intel (13.0+) | requirements-macos-x64.hashes.lock | macosx_13_0_x86_64 |
| macOS Apple Silicon (13.0+) | requirements-macos-arm64.hashes.lock | macosx_13_0_arm64 |

`requirements-macos.lock` is the historical shared **version input** (also
used by host development/test setup). It is not an installation lock for the
bundled runtime. Each target lock authorizes exactly one published wheel per
pin, with a SHA-256 and exact filename. All three locks must match the input
pins; transitive dependencies must be explicitly pinned.

## Build/cache behavior

Both builders call `wheel_lock.install()`. On a cache miss it runs pip
download in hash-checking, binary-only mode, targeting CPython 3.12 and the
selected platform. It downloads into an empty staging directory and promotes
only a complete verified wheel set. On every cache hit it checks the directory
contents, rejects links and non-files, and hashes every wheel against the
reviewed lock before installing. Installation is offline (`--no-index`),
binary-only and hash-required; pip resolves dependencies without ignoring them,
ignores preinstalled packages so they cannot bypass hash checking, and finishes
with `pip check`. The release manifest records the verified wheel filenames,
hashes, target and lock SHA-256.

Cache layout under the existing platform CACHE root:
`wheels-v2/<target>/<sha256-of-lockfile>/`. Old `wheels/` directories are not
used. A corrupt, incomplete or unexpected cache fails the build. Review the
failure, remove **only** that target/lock cache directory, and rerun to
download from PyPI; never replace a reviewed hash with a computed cache hash.
A valid complete cache requires no network for the Python wheel installation.
The complete desktop build can still require other downloads/tools.

## Updating the locks (review required)

1. Update shared pins intentionally; do not silently upgrade dependencies.
2. For each pin, read the exact release's PyPI JSON endpoint,
   `https://pypi.org/pypi/<name>/<version>/json`. Choose a non-yanked compatible
   binary wheel from `urls` for CPython 3.12 and the target above, and copy
   `filename` and `digests.sha256` into the corresponding target lock.
   Do not use the first download's hash as its trust anchor; do not use a
   source archive or hashes from an existing cache or release manifest.
3. Download to an empty wheelhouse, using the new lock and
   `python -m pip download --require-hashes --only-binary=:all: --no-deps
   --platform PLATFORM --python-version 3.12 --implementation cp --abi cp312
   --index-url https://pypi.org/simple --dest WHEELHOUSE -r LOCK`
   (substitute the target's values).
4. Compare the actual bytes to the published SHA-256, inspect wheel METADATA
   for all active Requires-Dist entries on each target (including environment
   markers), then run the offline tests and full builds on each intended OS.
5. Review the pin/filename/hash changes and source metadata before committing.
   Missing upstream wheel or checksum is a build/review blocker, never a
   reason to bypass hashes.

Run the network-free contract suite:
`python -m unittest discover -s desktop -p test_wheel_lock.py -v`.
It uses temporary fixtures and an isolated local pip installation.

This policy covers packaged core Python wheels, not host/test tools, Node/MSYS2,
derived FFmpeg binaries, optional model installs or other runtime downloads.
It does not change signing or notarization. For release with the new policy,
perform a fresh full build rather than resuming a bundle assembled before it.
