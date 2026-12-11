"""Convert a trusted WeChat game project ZIP with the preinstalled TapTap extension."""
import sys
if sys.version_info < (3, 12) and __name__ == "__main__":  # ai-game-studio interpreter selection
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    for _dir in (_here, os.path.join(_here, 'scripts'), os.path.join(os.path.dirname(_here), 'scripts')):
        if os.path.isfile(os.path.join(_dir, '_pyguard.py')):
            sys.path.insert(0, _dir)
            import _pyguard
            _pyguard.ensure()
            break
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

if __package__:
    from .game_build import unpack
else:
    from game_build import unpack


# This is the same extension API used by the source project's Linux build.
RUN = """
const [entry, source, target, gameVersion] = process.argv.slice(1);
require(entry).convertWechatToTap({source, target, gameVersion}).catch(error => {
    console.error(error.message);
    process.exitCode = 1;
});
"""


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            value.update(chunk)
    return value.hexdigest()


def convert(source, output, extension, version):
    if os.path.lexists(output):
        raise ValueError("Choose a new output file")
    if not version.strip() or len(version) > 128 or not version.isprintable():
        raise ValueError("Expected a printable product version")
    extension = extension.resolve(strict=True)
    package = json.loads((extension / "package.json").read_bytes())
    if package.get("name") != "taptap-minigame-tools":
        raise ValueError("Expected a TapTap minigame tools extension")
    converter = extension / "converter"
    # The extension attempts npm install if converter/node_modules is missing.
    for required in ("node_modules/@babel/core/package.json", "wx_unity_converter/wx_unity.js",
                     "wx_unity_converter/check-version.js"):
        if not (converter / required).is_file():
            raise ValueError("Incomplete local converter: " + required)
    with tempfile.TemporaryDirectory(dir=output.parent.resolve()) as tmp:
        work = Path(tmp)
        project = work / "wechat"
        project.mkdir()
        unpack(source, project)
        if not all((project / name).is_file() for name in ("game.js", "game.json")):
            raise ValueError("Expected game.js and game.json at the project ZIP root")
        stage = work / "conversion"
        proc = subprocess.run(["node", "-e", RUN, str(extension / "dist/converter-ts.js"),
                               str(project), str(stage), version], cwd=work,
                              capture_output=True, text=True, timeout=300, check=False)
        if proc.returncode:
            raise ValueError("TapTap converter failed: " + (proc.stderr or proc.stdout)[-600:])
        counts = re.search(r"Babel转换完成: 成功 (\d+), 跳过 (\d+), 失败 (\d+)", proc.stdout)
        if counts is None and "Babel已转换，跳过" not in proc.stdout:
            raise ValueError("Missing Babel conversion receipt")
        if counts and int(counts[3]):
            raise ValueError("Incomplete Babel conversion")
        if "跳过不支持的插件:" in proc.stdout:
            raise ValueError("Converter skipped a required project plugin")
        product = stage / "game.zip"
        with zipfile.ZipFile(product) as archive:
            if archive.testzip() is not None:
                raise ValueError("Output ZIP failed CRC verification")
            config = json.loads(archive.read("game.json"))
            if config.get("productVersion") != version or not config.get("convertScriptVersion"):
                raise ValueError("Missing converted version metadata")
            runtime = (converter / "wx_unity_converter/wx_unity.js").read_bytes()
            with archive.open("game.js") as entry:
                prefix = b"/* Unity Converter Injection */\n" + runtime
                if not runtime or entry.read(len(prefix)) != prefix:
                    raise ValueError("Missing injected TapTap runtime")
            if archive.read("check-version.js") != (converter / "wx_unity_converter/check-version.js").read_bytes():
                raise ValueError("Version checker differs from the converter")
        receipt = {"input_sha256": digest(source), "output_sha256": digest(product),
                   "output_bytes": product.stat().st_size, "extension_version": package["version"],
                   "converter_version": config["convertScriptVersion"], "product_version": version,
                   "babel": (dict(zip(("success", "skipped", "failed"), map(int, counts.groups())))
                             if counts else {"already_converted": True})}
        os.link(product, output)
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--extension", required=True, type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        receipt = convert(args.input, args.output, args.extension, args.version)
    except (ValueError, OSError, KeyError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(1, str(exc) + "\n")
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
