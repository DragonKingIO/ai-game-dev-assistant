"""Host-neutral interface for the packaged offline stages. Never implicitly submit a job."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
EVIDENCE = ROOT / "references/portable-evidence.json"
TOOLS = {
    "review-plan": ("review_plan.py","Select shot stills, cut pairs and motion ranges from supplied timing. No media or visual judgement. See references/quality.md.", "json"),
    "drive-plan": ("migration_plan.py","Plan deduplication against caller-provided metadata; no login, copy or upload.", "json"),
    "blender-source": ("blender_cache_preflight.py","Inspect an explicitly supplied local/previously mounted cache.", "json"),
    "blender-join": ("restore_blender_parts.py","Verify the pinned split archive and assemble into a NEW local output.", "json"),
    "ue-validate": ("ue_evidence.py","Offline evidence-shape check; never certifies a deployment.", "json"),
    "ue-payload": ("ue_payload.py","Prepare a pinned, reviewed UE 5.8.4 worker payload; never execute it.", "python_source"),
}
def output(value): print(json.dumps(value,ensure_ascii=False,indent=2))
def evidence():
    return json.loads(EVIDENCE.read_text(encoding="utf-8"))

def contract():
    return {"schema":"ai-game-studio/portable/v1","name":"ai-game-studio","version":(ROOT/'VERSION').read_text().strip(),
        "skill":"SKILL.md","model_provider_required":False,"transport_required":False,"external_account_for_offline_commands":False,
        "cli":["python3","scripts/studio.py"],"discovery_commands":["portable describe","capabilities","tools","plan <module>"],
        "optional_mcp":{"transport":"stdio","entrypoint":"scripts/mcp_server.py","auto_register":False},
        "release_evidence":"portable evidence","release_level":evidence()["published_release_level"],"host_scope":"CLI / terminal-capable agents; POSIX installer; cloud jobs require separately configured authorization.",
        "owner_workspace_tools":{"entry":["python3","scripts/studio.py","campaign","--state","<private-campaign>"],"commands":["workspace-stage","workspace-blender","workspace-ue5","workspace-benchmark"],"requires_existing_supervised_lease":True,"automatically_allocates":False,"docs":"references/adaptive-workspace.md","ue5_docs":"references/unreal.md#ue5-分阶段执行"},
        "offline_tools":[{"name":n,"help":d,"output_format_on_success":fmt,"cloud_compute_units":0} for n,(_,d,fmt) in TOOLS.items()]}
def main(argv=None):
    argv=list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in TOOLS:
        name=argv[0]
        result=subprocess.run([sys.executable,"-B",str(HERE/TOOLS[name][0]),*argv[1:]],check=False)
        return result.returncode
    parser=argparse.ArgumentParser(prog="studio.py portable",description=__doc__)
    subs=parser.add_subparsers(dest="op",required=True)
    subs.add_parser("describe",help="Machine-readable interface, no account, network or model access.")
    subs.add_parser("evidence",help="Sanitized evidence index: historical pass, local-only, and open gates.")
    for name,(_,desc,_) in TOOLS.items():subs.add_parser(name,help=desc)
    args=parser.parse_args(argv)
    output(contract() if args.op=="describe" else evidence())
    return 0
if __name__=="__main__":sys.exit(main())
