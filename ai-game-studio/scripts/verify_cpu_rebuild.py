"""Verify the last two consecutive released CPU receipts on the original ledger."""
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

import cpu_object
import multi_meter


def verify(state):
    ledger = json.loads((state / "campaign.json").read_bytes())
    attempts = list(ledger["attempts"])
    # Later reconciled jobs cannot invalidate the original pair of CPU receipts.
    later_recipes = {"workspace", "cpu-h5", "t4-h5", "cpu-ue-project", "cpu-blender-restore", "cpu-blender-cache", "cpu-kokoro", "cpu-godot", "cpu-godot-native", "t4-godot-vulkan", "l4-object-infer", "t4-object-infer", "t4-blender-render", "t4-triposr", "l4-trellis"}
    while attempts and attempts[-1].get("recipe") in later_recipes:
        if attempts[-1].get("state") not in ("released", "externally_blocked", "not_submitted"):
            raise ValueError("subsequent attempt still needs reconciliation")
        attempts.pop()
    first = len(attempts) - 2
    attempts = attempts[-2:]
    if len(attempts) != 2 or multi_meter.has_lease(state, ledger):
        raise ValueError("two completed attempts required")
    reports = []
    for index, row in enumerate(attempts, start=first):
        if (row.get("recipe") != "cpu-object-restore" or row["state"] != "released"
                or row.get("exit_code") != 0 or not re.fullmatch("[a-f0-9]{32}", row["id"])
                or row["after"]["active"] or float(row["after"]["rate"]) != 0):
            raise ValueError("expected consecutive reconciled CPU restorations")
        rid = row["id"]
        stopped = json.loads((multi_meter.attempt_dir(state, ledger, index) / "terminated" / (rid + ".json")).read_bytes())
        if (stopped.get("confirmed_stop") is not True or stopped.get("hardware") != "cpu"
                or stopped.get("attempt_id") != rid):
            raise ValueError("missing CPU release confirmation")
        report = cpu_object.verify(state / (rid + "-cpu-object-restore.zip"), row["weight"])
        if report["boot_sha256"] != row.get("boot_sha256"):
            raise ValueError("receipt and ledger disagree")
        reports.append(report)
    if reports[0]["boot_sha256"] == reports[1]["boot_sha256"] or len(reports[0]["resources"]) != 2:
        raise ValueError("first CPU must restore both objects and second CPU must have a distinct boot")
    return dict(rebuilt=True, both_restored_weight=len(reports[1]["resources"]) == 2, instances=reports)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    try:
        print(json.dumps(verify(parser.parse_args().state), indent=2))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise SystemExit(str(exc))
