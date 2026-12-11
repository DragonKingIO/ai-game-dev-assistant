"""Stage a bounded single-object read ticket for an owner-run campaign."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib import error, request
import cpu_object
import transfer_worker


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


PUBLISHER = ('https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/resolve/'
             '462165984030d82259a11f4367a4eed129e94a7b/sd_xl_base_1.0.safetensors')


def stage(source, output, registry=None, pin_name=None):
    pinned = source == "registered-blender-scene"
    if pinned != (registry is not None and pin_name is not None) or ((registry is None) != (pin_name is None)):
        raise ValueError("Registered scene requires its registry and pin")
    pin = None
    if pinned:
        import profiles
        import resource_pin
        with profiles.directory_lock(registry) as fd:
            pin = resource_pin.selected(fd, profiles.load(fd), pin_name)
        if not 16 <= pin["size"] < 8 << 20:
            raise ValueError("Outside the supported Blender scene envelope")
    opener = request.build_opener(NoRedirect)
    if source == 'public-sdxl':
        try:
            with opener.open(request.Request(PUBLISHER + '?download=true&nonce=' + str(time.time_ns()),
                                             method='HEAD'), timeout=15):
                raise ValueError('Expected a publisher ticket')
        except error.HTTPError as exc:
            with exc:
                if exc.code not in (301, 302, 303, 307, 308):
                    raise ValueError('Publisher unavailable') from None
                url = exc.headers.get('Location', '')
        allowed_host = transfer_worker.MODEL_HOST
        size = cpu_object.WEIGHT[1]
    else:
        if sys.stdin.isatty():
            raise ValueError('Use authenticated connector output over a private pipe')
        if pinned:
            raw = sys.stdin.buffer.read(32769)
            if len(raw) > 32768:
                raise ValueError("Oversized connector envelope")
            envelope = json.loads(raw)
            if not isinstance(envelope, dict) or set(envelope) != {"drive_id", "url"} or envelope["drive_id"] != pin["drive_id"]:
                raise ValueError("Unexpected connector object")
            url = envelope["url"]
        else:
            url = sys.stdin.buffer.readline(16385).decode('ascii').strip()
        allowed_host = transfer_worker.ATTACHMENT_HOST
        if pinned:
            size = pin["size"]
        elif source == "private-blender-scene":
            from cpu_blender import SCENE_SIZE
            size = SCENE_SIZE
        else:
            size = cpu_object.TOOLS[1]
    host, _, expires = transfer_worker.signed_target(url)
    if host != allowed_host or expires < time.time() + (120 if pinned else 75):
        raise ValueError('Wrong host or insufficient ticket lifetime')
    req = request.Request(url, headers={'Range': 'bytes=0-15', 'Accept-Encoding': 'identity'})
    with opener.open(req, timeout=15) as response:
        if (response.status != 206 or response.headers.get('Content-Range') != f'bytes 0-15/{size}'
                or len(response.read(17)) != 16):
            raise ValueError('Range preflight failed')
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        part = Path(tmp) / 'ticket'
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as dest:
            if pinned:
                json.dump({"drive_id":pin["drive_id"], "url":url}, dest)
            else:
                dest.write(url)
        os.replace(part, output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', choices=['public-sdxl', 'private-tools', 'private-blender-scene', 'registered-blender-scene'])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument("--resource-registry", type=Path)
    parser.add_argument("--scene-pin")
    args = parser.parse_args()
    try:
        stage(args.source, args.output, args.resource_registry, args.scene_pin)
    except (OSError, ValueError, UnicodeError, transfer_worker.Failure):
        parser.exit(1, 'Ticket preflight failed; no new ticket was staged.\n')
    print('Read-only object ticket staged.')
