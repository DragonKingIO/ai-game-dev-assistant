"""Recover and validate the registered private R4 UE project on a fresh Linux CPU."""
import hashlib
import json
import os
from pathlib import Path
import platform
import tempfile
import time
import zipfile

SHA = "5577d0106537da0a967a8a71d03a65d2dde564abae60cbdc18c7b1ca17c97385"
SIZE = 89615879
SNAPSHOT = "3c1b6764515651648a4eac8642c27e9ac3f3c7fc0d20ef19c719a0c7678b9bb8"
DESCRIPTOR = "CloudDrive/CloudDrive.uproject"
ASSETS = {
    "CloudDrive/Content/CloudDrive/CityCircuit.umap":"25f483c7b4b78b502a378575ba2c4841bcecadc2bb4d080fc35461d653c61e3b",
    "CloudDrive/Content/CloudDrive/BP_RoadMarker.uasset":"e5b629a4f765ca11ed4a8b41a3229ded409a6e5a04ac32bb0e3683e90df844f1",
    "CloudDrive/Content/VehicleTemplate/Blueprints/SportsCar/BP_VehicleAdvSportsCar.uasset":"678e82f88ec34a052ba545abaaf1d671b1464a4b7bf3cf82e584d41508089600",
}


def bundle(output):
    here = Path(__file__).resolve()
    with zipfile.ZipFile(output,"x",zipfile.ZIP_DEFLATED) as z:
        z.write(here,"__main__.py")
        z.write(here.with_name("transfer_worker.py"),"transfer_worker.py")
        z.write(here.parents[1]/"unreal/job.py","ue_job.py")


def validate(path):
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist())>16384:
            raise ValueError("Oversized UE project receipt")
        if z.namelist()==["failure.json"]:
            row=json.loads(z.read("failure.json"))
            raise ValueError(f"UE project failure at {row['stage']}: {row['error']}")
        if sorted(z.namelist())!=["CloudDrive.uproject","receipt.json"]:
            raise ValueError("Missing UE project proof")
        row=json.loads(z.read("receipt.json"))
        if (row["system"]!="Linux" or row["sha256"]!=SHA or row["snapshot"]!=SNAPSHOT
                or row["files"]!=4284 or row["assets"]!=ASSETS or row["ddc_files"]!=3943
                or row["descriptor_sha256"]!=hashlib.sha256(z.read("CloudDrive.uproject")).hexdigest()
                or not json.loads(z.read("CloudDrive.uproject").decode("utf-8-sig")).get("FileVersion")):
            raise ValueError("Unexpected project contents")
    return row


def main():
    import transfer_worker
    import ue_job
    out=Path(os.environ["STUDIO_OUTPUT"])
    stage="source"
    try:
        ticket=Path(os.environ["STUDIO_INPUT"])
        record=json.loads(ticket.read_bytes())
        ticket.unlink()
        if (record["sha256"]!=SHA or record["size"]!=SIZE
                or transfer_worker.signed_target(record["url"])[0]!=transfer_worker.ATTACHMENT_HOST):
            raise ValueError("Unregistered checkpoint")
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            cache=root/"objects"
            state=root/"state"
            state.mkdir()
            began=time.monotonic()
            if transfer_worker.download(record,cache)!="committed":
                raise ValueError("Expected fresh object cache")
            took=time.monotonic()-began
            cfg=dict(action="restore",uproject=DESCRIPTOR,project_sha256=SHA)
            stage="archive_restore"
            cold=root/"cold"
            cold.mkdir()
            began=time.monotonic()
            with (cache/SHA).open("rb") as src:
                _, restored=ue_job.restore_project(cfg,None,src,state,cold)
            unpack_s=time.monotonic()-began
            stage="snapshot_restore"
            warm=root/"warm"
            warm.mkdir()
            began=time.monotonic()
            descriptor, verified=ue_job.restore_project(dict(action="restore",uproject=DESCRIPTOR,snapshot=restored["snapshot"]),None,None,state,warm)
            snapshot_s=time.monotonic()-began
            if restored!=verified:
                raise ValueError("Snapshot round-trip mismatch")
            project=warm/"project"
            results=dict(system=platform.system(),sha256=SHA,download_s=took,archive_restore_s=unpack_s,
                         snapshot_restore_s=snapshot_s,assets={k:ue_job.file_sha(project/k) for k in ASSETS},
                         descriptor_sha256=ue_job.file_sha(descriptor),ddc_files=sum(1 for f in (project/"Cache/FilesystemDDC").rglob("*.udd") if f.is_file()),**restored)
            with zipfile.ZipFile(out,"x") as z:
                z.write(descriptor,"CloudDrive.uproject")
                z.writestr("receipt.json",json.dumps(results))
    except Exception as exc:
        if out.exists():raise
        with zipfile.ZipFile(out,"x") as z:
            z.writestr("failure.json",json.dumps(dict(stage=stage,error=type(exc).__name__)))

if __name__=="__main__":
    main()
