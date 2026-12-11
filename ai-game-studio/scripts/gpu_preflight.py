"""Take one bounded sample on an owner's already-funded Colab session."""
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
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

import compute

MODELS = {
    "G4": r"NVIDIA RTX PRO 6000 Blackwell Server Edition",
    "A100": r"NVIDIA A100(?:[- ](?:SXM4|PCIE))?[- ](?:40|80)GB",
    "H100": r"NVIDIA H100(?: PCIe| NVL| 80GB HBM3)?",
    "L4": r"(?:NVIDIA )?L4",
    "T4": r"(?:Tesla |NVIDIA )?T4",
}
WINDOW = 45
PROBE = """
def studio_gpu_sample():
    import json, subprocess, torch
    from google.colab import runtime
    if not getattr(runtime, '_IS_EXTERNAL_COLAB', False):
        raise ValueError('expected hosted runtime')
    rows = subprocess.check_output(['nvidia-smi', '--query-gpu=name,compute_cap,memory.total',
        '--format=csv,noheader,nounits'], text=True, timeout=5).strip().splitlines()
    if len(rows) != 1 or torch.cuda.device_count() != 1:
        raise ValueError('expected one visible GPU')
    name, cc, mib = map(str.strip, rows[0].split(','))
    prop = torch.cuda.get_device_properties(0)
    if cc != f'{prop.major}.{prop.minor}' or torch.ones(1, device='cuda').item() != 1:
        raise ValueError('CUDA execution or capability mismatch')
    print('STUDIO_GPU ' + json.dumps(dict(smi=name, cuda_name=prop.name, capability=cc,
        smi_mib=int(mib), cuda_mib=prop.total_memory // 1048576)))
studio_gpu_sample()
"""


def capability(value):
    if not re.fullmatch(r'[1-9][0-9]*\.[0-9]+', value):
        raise ValueError("expected major.minor CUDA compute capability")
    return tuple(map(int, value.split('.')))


def sample(args, home):
    deadline = time.monotonic() + WINDOW

    def call(*argv, code=None):
        left = deadline - time.monotonic()
        if left <= 0:
            raise ValueError("probe deadline expired")
        return compute.cli(home, list(argv), timeout=min(20, left), code=code)

    def inventory():
        rows = compute.assignments(call("sessions"))
        if len(rows) != 1 or next(iter(rows.values())) != (args.session, args.gpu):
            raise ValueError("need exactly one matching named assignment")
        return next(iter(rows))

    def billing():
        raw = call("usage")
        balance, rate = compute.usage(raw)
        # Official CLI rounds both displays to hundredths. Round against approval.
        upper = rate + 0.005
        if (re.findall(r"^Active assignments: (\d+)$", raw, re.M) != ["1"]
                or rate <= 0 or upper > args.max_cu_per_hour
                or upper * WINDOW / 3600 > min(balance - 0.005, args.window_cu)):
            raise ValueError("unknown, ambiguous or over-limit account rate/balance")
        return rate

    endpoint = inventory()
    before = billing()
    # A local RPC timeout alone cannot cancel a queued kernel cell.
    expires = time.time() + min(15, deadline - time.monotonic())
    cell = (f"import subprocess, sys, time\nleft = {expires!r} - time.time()\n"
            f"if left > 0:\n    print(subprocess.check_output([sys.executable, '-c', {PROBE!r}], "
            "text=True, timeout=min(12, left)), end='')")
    raw = call("exec", "-s", args.session, "--timeout", "15", code=cell)
    after = billing()
    if inventory() != endpoint:
        raise ValueError("assignment changed during sample")
    hits = re.findall(r'^STUDIO_GPU (.+)$', raw, re.M)
    if len(hits) != 1:
        raise ValueError("missing unique GPU sample")
    actual = json.loads(hits[0])
    if not all(re.fullmatch(MODELS[args.gpu], actual[k], re.I) for k in ("smi", "cuda_name")):
        raise ValueError("remote GPU model disagrees with requested Colab variant")
    if min(actual["smi_mib"], actual["cuda_mib"]) <= 0:
        raise ValueError("unknown device memory")
    passed = (capability(actual['capability']) >= capability(args.min_cc)
              and min(actual['smi_mib'], actual['cuda_mib']) >= args.min_vram_mib)
    return dict(passed=passed, variant=args.gpu, **actual, rate_before=before,
                rate_after=after, min_cc=args.min_cc, min_vram_mib=args.min_vram_mib)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--gpu", choices=MODELS, required=True)
    p.add_argument("--session")
    p.add_argument("--sessions-file", type=Path)
    p.add_argument("--max-cu-per-hour", type=compute.number, required=True)
    p.add_argument("--window-cu", type=compute.number, required=True)
    p.add_argument("--min-cc", required=True)
    p.add_argument("--min-vram-mib", type=int, required=True)
    args = p.parse_args()
    capability(args.min_cc)
    if not args.session or args.session == "?" or not args.sessions_file:
        raise ValueError("no named funded session; no pre-allocation price or enforced CU cap")
    if args.window_cu > 5 or args.min_vram_mib < 1:
        raise ValueError("invalid window CU or memory threshold")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        shutil.copyfile(args.sessions_file, home / "sessions.json")
        result = sample(args, home)
    print(json.dumps(result, allow_nan=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (compute.Failure, ValueError, OSError, TypeError, KeyError, ArithmeticError) as exc:
        sys.exit(str(exc))
