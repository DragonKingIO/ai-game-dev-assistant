#!/usr/bin/env python3
"""Verify four pinned regular files and assemble the RC2 authorized Blender archive; never run Blender."""
import argparse, hashlib, json, os, shutil, tarfile, tempfile, posixpath
from pathlib import Path, PurePosixPath
PINS = (
 ("part00",100663296,"1caba028834e45885f5f122fbcbc318ae501a83b9a96d4114bbedc99b6db6364"),
 ("part01",100663296,"46a28a8b6b3ab3c4130825766ac75e56eaf73c7c050c7044c3573cb66a3164cf"),
 ("part02",100663296,"83320a6d0bf3e20754dadd51004e570c2a8ced56da858b25b58156bceba79dd0"),
 ("part03",66862468,"bc310c3875075f0687fccc6eaac1723f5dadcbd3114764b79de3a5007487a369"),
)
STEM="blender-4.3.2-linux-x64"
TOTAL=368852356
DIGEST="4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6"
def merge(parts,out):
    import stat
    if out.exists() or out.is_symlink(): raise ValueError("Output already exists")
    concat=hashlib.sha256();count=0;summary=[]
    fd,temp=tempfile.mkstemp(prefix=".merging-",dir=out.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            for suffix,size,want in PINS:
                name="blender-4.3.2-Linux."+suffix; h=hashlib.sha256();n=0
                fdin=os.open(parts/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fdin,"rb") as src:
                    st=os.fstat(src.fileno())
                    if not stat.S_ISREG(st.st_mode) or st.st_size!=size:raise ValueError("wrong part type/size: "+name)
                    while buf:=src.read(1024*1024):
                        n+=len(buf)
                        if n>size:raise ValueError("part grew")
                        h.update(buf);concat.update(buf);stream.write(buf)
                    if (n,h.hexdigest())!=(size,want):raise ValueError("part pin mismatch: "+name)
                count+=n;summary.append({"name":name,"bytes":n,"sha256":want})
            if (count,concat.hexdigest())!=(TOTAL,DIGEST):raise ValueError("full archive pin mismatch")
            stream.flush();os.fsync(stream.fileno())
        os.link(temp,out)
        return {"parts":summary,"archive_bytes":count,"archive_sha256":DIGEST}
    finally:Path(temp).unlink(missing_ok=True)
def check_scope(member):
    p=PurePosixPath(member.name)
    if not p.parts or p.parts[0]!=STEM or p.is_absolute() or ".." in p.parts or "\\" in member.name or not member.name.isprintable():
        raise ValueError("invalid archive member path")
    if not (member.isfile() or member.isdir() or member.issym() or member.islnk()) or member.issparse():
        raise ValueError("unsupported archive member type")
    if member.issym() or member.islnk():
        link=member.linkname
        if not link or not link.isprintable() or "\\" in link or PurePosixPath(link).is_absolute():
            raise ValueError("invalid archive link")
        target=posixpath.normpath(posixpath.join(posixpath.dirname(member.name),link) if member.issym() else link)
        if target!=STEM and not target.startswith(STEM+"/"):raise ValueError("link escapes archive root")
def scan_and_extract(archive,dest):
    if dest.exists() or dest.is_symlink():raise ValueError("Extraction directory must not exist")
    counts={"regular":0,"directories":0,"symlinks":0,"hardlinks":0}; expanded=0;seen=set()
    with tarfile.open(archive,"r|xz") as tf:
        for m in tf:
            check_scope(m)
            key=str(PurePosixPath(m.name))
            if key in seen:raise ValueError("duplicate archive pathname")
            seen.add(key)
            typ="directories" if m.isdir() else "symlinks" if m.issym() else "hardlinks" if m.islnk() else "regular"
            counts[typ]+=1;expanded+=m.size if m.isfile() else 0
            if len(seen)>160000 or expanded>(8<<30):raise ValueError("unpack limits exceeded")
    if shutil.disk_usage(dest.parent).free<expanded+(1<<30):raise ValueError("insufficient free disk")
    # Extract into an exclusive directory; data_filter also checks against the real filesystem at extraction time.
    if not hasattr(tarfile,"data_filter"):raise RuntimeError("tarfile extraction filters are required; run with Python 3.12+")
    dest.mkdir(mode=0o700)
    with tarfile.open(archive,"r|xz") as tf:
        tf.extractall(path=dest,filter="data")
    binary=dest/STEM/"blender"
    with binary.open("rb") as f:head=f.read(64)
    if len(head)!=64 or head[:6]!=b"\x7fELF\x02\x01" or int.from_bytes(head[18:20],"little")!=62:
        raise ValueError("expected x86-64 ELF binary")
    return {"archive_structure_passed":True,"entry_count":len(seen),"entry_types":counts,"regular_bytes":expanded,"safe_extraction_completed":True,"executable_format":"Linux ELF64 little-endian x86-64","blender_executed":False}
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--parts",type=Path,required=True);p.add_argument("--out",type=Path,required=True);p.add_argument("--extract-to",type=Path);a=p.parse_args()
    os.umask(0o077);r=merge(a.parts,a.out)
    if a.extract_to:r.update(scan_and_extract(a.out,a.extract_to))
    print(json.dumps(r,indent=2))
