"""Build the Windows x64 desktop snapshot, using the macOS builder's safe copy list.

Run --prepare before media-windows.sh, then run on Windows with --web-dir.
No credentials, user databases, model weights or development environments are copied.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import zipfile


DESKTOP = Path(__file__).resolve().parent
ROOT = DESKTOP.parent
signing_spec = importlib.util.spec_from_file_location('windows_signing', DESKTOP / 'windows_signing.py')
signing = importlib.util.module_from_spec(signing_spec)
signing_spec.loader.exec_module(signing)
CACHE = DESKTOP / '.cache/windows'
BUILD = DESKTOP / 'build-windows'
RELEASE = ROOT / 'release/windows-x64'
spec = importlib.util.spec_from_file_location('macos_distribution', DESKTOP / 'build-macos.py')
shared = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shared)
LOCK = {**shared.LOCK, **json.loads((DESKTOP / 'windows-lock.json').read_text())}
MEDIA_SOURCES = [*shared.media.SOURCES[1:], tuple(LOCK['zlib'][key] for key in ('name', 'url', 'sha256'))]
shared.media.CACHE = CACHE


def run(*args, **kwargs):
    print('+', ' '.join(map(str, args)), flush=True)
    return subprocess.run(list(map(str, args)), check=True, **kwargs)


def prepare():
    CACHE.mkdir(parents=True, exist_ok=True)
    for item in [LOCK['electron'], LOCK['python'], *LOCK['fonts']]:
        shared.media.download(**item)
    # Same FFmpeg/x264 sources as Mac, plus static zlib for PNG decoding.
    for name, url, sha in MEDIA_SOURCES:
        shared.media.download(name, url, sha)


def pe_arch(path):
    with Path(path).open('rb') as stream:
        if stream.read(2) != b'MZ':
            raise ValueError(f'Not a PE executable: {path}')
        stream.seek(0x3c)
        offset = int.from_bytes(stream.read(4), 'little')
        stream.seek(offset)
        if stream.read(4) != b'PE\0\0':
            raise ValueError(f'Invalid PE header: {path}')
        return int.from_bytes(stream.read(2), 'little')


def build(web, channel='preview'):
    BUILD, _ = signing.channel_paths(channel)
    source_commit = signing.checkout_commit(channel)
    if os.name != 'nt':
        raise RuntimeError('Build/test this package on Windows x64; --prepare works on macOS too.')
    if not (web / 'index.html').is_file():
        raise RuntimeError('Missing frozen production dashboard.')
    media = CACHE / 'media'
    for name in ['ffmpeg.exe', 'ffprobe.exe']:
        if pe_arch(media / 'bin' / name) != 0x8664:
            raise ValueError('Media tools must target Windows x64.')
    prepare()
    app = BUILD / 'FrameWeaver'
    if app.exists():
        shutil.rmtree(app)
    app.mkdir(parents=True)
    with zipfile.ZipFile(CACHE / LOCK['electron']['name']) as archive:
        archive.extractall(app)
    (app / 'electron.exe').rename(app / 'FrameWeaver.exe')
    resources = app / 'resources'
    (resources / 'default_app.asar').unlink(missing_ok=True)
    wrapper, runtime = resources / 'app', resources / 'runtime'
    wrapper.mkdir()
    for name in ['main.cjs', 'preload.cjs', 'startup.html', 'startup.cjs']:
        shutil.copy2(DESKTOP / name, wrapper / name)
    package = json.loads((DESKTOP / 'package.json').read_text())
    package.update(version=LOCK['version'], description='FrameWeaver video studio for Windows x64')
    (wrapper / 'package.json').write_text(json.dumps(package, indent=2), encoding='utf-8')
    runtime.mkdir()
    shared.copy_code(runtime / 'app')
    shutil.copytree(web, runtime / 'web')
    shutil.copytree(ROOT / 'extension', runtime / 'extension', ignore=shutil.ignore_patterns('*.pem','*.crx','_metadata','.DS_Store'))
    shutil.copytree(media, runtime / 'media')
    shutil.copy2(DESKTOP / 'HUONG-DAN-WINDOWS.html', runtime / 'HUONG-DAN-WINDOWS.html')
    with tarfile.open(CACHE / LOCK['python']['name']) as archive:
        archive.extractall(runtime, filter='data')
    python = runtime / 'python/python.exe'
    if pe_arch(python) != 0x8664:
        raise ValueError('Bundled Python must target Windows x64.')
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE':'1', 'PYTHONUTF8':'1', 'PYTHONNOUSERSITE':'1', 'PIP_DISABLE_PIP_VERSION_CHECK':'1'}
    wheels = CACHE / 'wheels'
    wheels.mkdir(exist_ok=True)
    run(python, '-m', 'pip', 'download', '--only-binary=:all:', '--dest', wheels, '-r', DESKTOP / 'requirements-macos.lock', env=env)
    run(python, '-m', 'pip', 'install', '--no-index', '--find-links', wheels, '-r', DESKTOP / 'requirements-macos.lock', env=env)
    run(python, '-m', 'pip', 'check', env=env)
    for folder in (runtime / 'python').rglob('__pycache__'):
        shutil.rmtree(folder)
    fonts = runtime / 'fonts'
    fonts.mkdir()
    with zipfile.ZipFile(CACHE / LOCK['fonts'][0]['name']) as archive:
        for name in ['DejaVuSans.ttf','DejaVuSans-Bold.ttf','DejaVuSerif.ttf','DejaVuSansMono.ttf']:
            member = next(n for n in archive.namelist() if n.endswith('/ttf/' + name))
            (fonts / name).write_bytes(archive.read(member))
        member = next(n for n in archive.namelist() if n.endswith('/LICENSE'))
        (fonts / 'DejaVu-LICENSE.txt').write_bytes(archive.read(member))
    for item in LOCK['fonts'][1:]:
        shutil.copy2(CACHE / item['name'], fonts / item['name'])
    from PIL import Image, ImageDraw, ImageFont
    icon = Image.new('RGBA',(256,256));draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((10,10,246,246),radius=45,fill='#8255EE')
    font = ImageFont.truetype(str(fonts / 'DejaVuSans-Bold.ttf'),85)
    draw.text((128,125),'FW',font=font,anchor='mm',fill='white')
    icon.save(BUILD / 'icon.ico',sizes=[(16,16),(32,32),(48,48),(128,128),(256,256)])
    manifest = {'application':'FrameWeaver','version':LOCK['version'],'platform':'win32','arch':'x64',
                'channel':channel,'signed':False if channel=='preview' else None,'signing_stage':'prepackaging',
                'source_commit':source_commit,
                'runtime_assets':[LOCK['electron'],LOCK['python'],*LOCK['fonts']],
                'media_sources':[{'name':n,'url':u,'sha256':s} for n,u,s in MEDIA_SOURCES],
                'wheels':{p.name:shared.digest(p) for p in sorted(wheels.glob('*.whl'))}}
    (runtime / 'BUILD-MANIFEST.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print('Build complete; package the installer, then run smoke-windows.py.', flush=True)


def finalize(channel='preview'):
    BUILD, RELEASE = signing.channel_paths(channel)
    app = BUILD / 'FrameWeaver'
    suffix = '' if channel == 'preview' else '-beta'
    output = RELEASE / f'FrameWeaver-{LOCK["version"]}-Windows-x64{suffix}-manifest.json'
    sums = RELEASE / 'SHA256SUMS-WINDOWS.txt'
    # A failed re-finalization must not leave a previous release marker behind.
    for previous in [*RELEASE.glob('*-manifest.json'), sums]:
        previous.unlink(missing_ok=True)
    manifest = json.loads((app / 'resources/runtime/BUILD-MANIFEST.json').read_text(encoding='utf-8'))
    if manifest.get('channel') != channel or manifest.get('signing_stage') != 'prepackaging':
        raise RuntimeError('Staged runtime channel does not match finalization channel.')
    if channel == 'beta' and not manifest.get('source_commit'):
        raise RuntimeError('Beta requires source commit provenance.')
    installer = signing.installer_path(RELEASE, channel)
    report_path = RELEASE / 'VERIFICATION-WINDOWS.json'
    report_hash = signing.sha256(report_path)
    report = json.loads(report_path.read_text(encoding='utf-8'))
    evidence = signing.verify(installer, channel)
    signing.validate_smoke(report, evidence, channel, manifest.get('source_commit'))
    if channel == 'beta':
        staged_app = signing.verify(app / 'FrameWeaver.exe', channel)
        if staged_app != report['installed_app_authenticode']:
            raise RuntimeError('Installed application does not match signed staged application.')
    manifest.update(signed=channel == 'beta', signing_stage='verified',
                    authenticode_status=evidence['status'], authenticode=evidence)
    if channel == 'beta':
        manifest['installed_app_authenticode'] = report['installed_app_authenticode']
        manifest['uninstaller_authenticode'] = report['uninstaller_authenticode']
    sources = RELEASE / f'FrameWeaver-{LOCK["version"]}-Windows-x64-media-sources.zip'
    with zipfile.ZipFile(sources,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        for name,url,sha in MEDIA_SOURCES:
            archive.write(CACHE / name,'media-sources/'+name)
        for name in ['media-windows.sh','windows-lock.json','README-WINDOWS.md']:
            archive.write(DESKTOP / name,name)
        archive.writestr('MEDIA-SOURCE-README.txt',
            'Rebuild the included GPL FFmpeg/x264 tools with static zlib in an MSYS2 UCRT64 shell.\n'
            'Install make, diffutils, mingw-w64-ucrt-x86_64-gcc, mingw-w64-ucrt-x86_64-pkgconf and mingw-w64-ucrt-x86_64-nasm.\n'
            'Extract this ZIP into an empty folder, then run:\n'
            'mkdir -p desktop/.cache/windows\n'
            'cp media-sources/* desktop/.cache/windows/\n'
            'cp media-windows.sh desktop/\n'
            'bash desktop/media-windows.sh\n'
            'Output: desktop/.cache/windows/media/bin/ffmpeg.exe and ffprobe.exe.\n')
        archive.writestr('media-sources/SHA256SUMS', ''.join(f'{s}  {n}\n' for n,u,s in MEDIA_SOURCES))
    shutil.copy2(DESKTOP / 'README-WINDOWS.md', RELEASE / 'README-WINDOWS.md')
    files=[installer,sources,report_path,RELEASE/'README-WINDOWS.md']
    manifest['files']={p.name:{'sha256':shared.digest(p),'bytes':p.stat().st_size} for p in files}
    if manifest['files'][report_path.name]['sha256'] != report_hash:
        raise RuntimeError('Smoke report changed during finalization.')
    if manifest['files'][installer.name]['sha256'] != evidence['sha256']:
        raise RuntimeError('Installer changed after signing verification.')
    # Reuse the exact digests recorded in the final manifest, not a pre-sign hash.
    output.write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    sums.write_text(''.join(f'{entry["sha256"]}  {name}\n' for name,entry in manifest['files'].items())
                    + f'{signing.sha256(output)}  {output.name}\n',encoding='utf-8')


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare',action='store_true')
    parser.add_argument('--finalize',action='store_true')
    parser.add_argument('--channel', choices=signing.CHANNELS, default='preview')
    parser.add_argument('--web-dir',type=Path,default=DESKTOP/'web')
    args=parser.parse_args()
    if args.prepare: prepare()
    elif args.finalize: finalize(args.channel)
    else: build(args.web_dir.resolve(), args.channel)
