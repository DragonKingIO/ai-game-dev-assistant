"""Run the fixed PBR beacon recipe from the owner CLI."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

from pbr_receipt import verify_beacon

MODULE = Path(__file__).resolve().parents[1] / 'modules/blender_pbr_beacon.py'
FRAMES = ('beacon_f01.png', 'beacon_f13.png', 'beacon_f37.png')
ARTIFACTS = ('beacon.glb', 'beacon_mr.png', *FRAMES)


def sha(path):
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def run(source, albedo, output):
    source, albedo = (path.resolve(strict=True) for path in (source, albedo))
    if source.suffix.lower() != '.blend' or albedo.suffix.lower() != '.png':
        raise ValueError('Expected the trusted beacon .blend and its original .png albedo')
    if not source.is_file() or not albedo.is_file():
        raise ValueError('Expected regular input files')
    if os.path.lexists(output):
        raise FileExistsError(output)
    binary = os.getenv('STUDIO_BLENDER') or shutil.which('blender')
    if not binary:
        raise ValueError('Background Blender is required')
    binary = Path(binary).resolve(strict=True)
    source_sha, albedo_sha = sha(source), sha(albedo)
    with tempfile.TemporaryDirectory(dir=output.parent.resolve(strict=True)) as temporary:
        work = Path(temporary)
        files = work / 'artifacts'
        command = [binary, '--background', '--threads', '4', '--factory-startup', '--disable-autoexec',
                   '--python-exit-code', '1', '--python', MODULE, '--', source, albedo, files]
        try:
            result = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, stdout=sys.stderr,
                                    timeout=300, check=False)
        except subprocess.TimeoutExpired as exc:
            raise ValueError('Blender beacon bake/render exceeded 300 seconds') from exc
        if result.returncode:
            raise ValueError(f'Blender beacon bake/render failed with exit code {result.returncode}')
        receipt = json.loads((files / 'receipt.json').read_bytes())
        if receipt['source_sha256'] != source_sha or receipt['texture_sha256'] != albedo_sha:
            raise ValueError('Blender inputs changed during the run')
        receipt['glb'] = verify_beacon(files, receipt, albedo_sha)
        for name, size in [('beacon_mr.png', 512), *((name, 480) for name in FRAMES)]:
            with (files / name).open('rb') as stream:
                header = stream.read(24)
            signature = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
            if len(header) != 24 or not header.startswith(signature) or struct.unpack('>II', header[16:]) != (size, size):
                raise ValueError(f'Invalid PNG or dimensions in {name}')
        receipt['files'] = {name: {'sha256': sha(files / name), 'bytes': (files / name).stat().st_size}
                            for name in ARTIFACTS}
        receipt['compute_units_requested'] = 0
        archive = work / 'result.zip'
        with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as bundle:
            for name in ARTIFACTS:
                bundle.write(files / name, name)
            bundle.writestr('receipt.json', json.dumps(receipt, indent=2) + '\n')
        os.link(archive, output)
    return receipt
