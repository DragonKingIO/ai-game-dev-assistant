"""Build a reproducible source distribution from public project paths."""
import argparse
import hashlib
from pathlib import Path
import tempfile
import zipfile

ROOT=Path(__file__).resolve().parents[1]
PATHS=('SKILL.md','examples/sculta/*.sculta','VERSION','README.md','client-tests.md','install.py','agents/*.yaml','scripts/*.py','scripts/triposr-files.json', 'scripts/trellis-files.json', 'scripts/trellis-lock.txt', 'scripts/h5_cpu_fixture/*.json', 'scripts/h5_cpu_fixture/*.mjs', 'scripts/h5_cpu_fixture/*.js',
       'modules/*.py','modules/cocos_web.cjs','modules/wechat_ci.cjs','unreal/*.py','unreal/tests/*.py','references/*.md','references/*.json','tests/*.py','tests/restore-model-manifest.json',
       'configs/chatgpt/private-plugin.example.md','configs/chatgpt/tunnel-stdio.example.txt')


def build(folder=None):
    private_history = {"l4-acceptance.md", "l4-preview4.md", "test-accounting.md", "validation.md",
                       "compute-audit.md", "asset-audit.md", "engine-audit.md"}
    files=sorted({p for pattern in PATHS for p in ROOT.glob(pattern) if p.name not in private_history})
    folder=folder or ROOT/'dist'
    folder.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        archive=Path(tmp)/'skill.zip'
        with zipfile.ZipFile(archive,'w') as output:
            for p in files:
                if p.is_symlink() or p.stat().st_size>2**20:
                    raise ValueError(f'Unexpected package member: {p.name}')
                raw=p.read_bytes()
                raw.decode('utf-8')
                item=zipfile.ZipInfo('ai-game-studio/'+p.relative_to(ROOT).as_posix())
                item.external_attr=(0o100755 if p.stat().st_mode & 0o111 else 0o100644)<<16
                output.writestr(item,raw,compress_type=zipfile.ZIP_DEFLATED)
        with zipfile.ZipFile(archive) as output:
            assert not output.testzip()
        digest=hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.replace(folder/'skill.zip')
    (folder/'SHA256SUMS').write_text(digest+'  skill.zip\n')
    print(f'{len(files)} files; sha256 {digest}')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, help='Build to a staging directory')
    build(parser.parse_args().output_dir)
