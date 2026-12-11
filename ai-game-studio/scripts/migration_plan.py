#!/usr/bin/env python3
"""Offline decision only; no login, provider SDK, copy, restore, or drive write."""
import argparse, hashlib, json, re, sys
from pathlib import Path

class Invalid(ValueError):
    pass

def require(ok, why):
    if not ok:
        raise Invalid(why)

def key(value):
    return isinstance(value, str) and bool(value.strip())

def evaluate(view):
    """Normalize provider-specific metadata to this small schema before use."""
    s, d, actor = view['source'], view['destination'], view.get('actor')
    require(key(actor) and key(s.get('owner')) and key(d.get('owner')), 'owner_or_actor_unknown')
    require(s['owner'] != d['owner'], 'same_owner_not_cross_account')
    require(actor == d['owner'], 'copy_actor_not_destination_owner')
    require(d.get('type') == 'private_folder' and d.get('restricted') is True
            and d.get('active') is True, 'destination_not_verified_private_live_folder')
    require(d.get('can_add') is True, 'destination_add_permission_unproven')
    require(s.get('type') == 'binary' and s.get('active') is True, 'source_not_verified_live_binary')
    require(s.get('can_copy') is True and s.get('can_download') is True,
            'source_copy_or_restore_permission_unproven')
    require(all(key(x) for x in [s.get('id'),d.get('id')]) and s['id'] != d['id'], 'bad_object_ids')
    digest, size = s.get('sha256'), s.get('size')
    require(isinstance(digest,str) and re.fullmatch(r'[a-f0-9]{64}',digest)
            and type(size) is int and size >= 0, 'unverified_source_digest_or_size')
    require(view.get('scan_complete') is True and isinstance(view.get('matching'), list),
            'target_dedupe_scan_incomplete')
    candidates = view['matching']
    # Caller performs one exact namespace + full digest lookup and finishes pagination.
    require(len(candidates) <= 1,'multiple_destination_matches_are_ambiguous')
    if not candidates:
        return {'decision':'copy_once_then_reinspect','sha256':digest,'size':size,'target_folder':d['id']}
    obj = candidates[0]
    require(key(obj.get('id')) and obj['id'] not in (s['id'],d['id']) and obj.get('type') == 'binary'
            and obj.get('active') is True and obj.get('parent') == d['id']
            and obj.get('owner') == d['owner'] and obj.get('can_download') is True,
            'candidate_not_isolated_live_destination_object')
    require(obj.get('sha256') == digest and type(obj.get('size')) is int and obj['size'] == size,
            'candidate_content_mismatch')
    return {'decision':'reuse_same_object_then_refetch','target_id':obj['id'],'sha256':digest,'size':size}

def restore_check(plan, got, folder):
    """Check a private local file that caller fetched by the target object ID.
    This verifies bytes only; the caller must also provide trusted provider fetch evidence."""
    require(plan.get('decision') == 'reuse_same_object_then_refetch','no_verified_target')
    require(got.get('origin_id') == plan['target_id'] and got.get('fresh_provider_fetch') is True,
            'not_attested_destination_fetch')
    require(Path(folder).is_file() and not Path(folder).is_symlink(), 'not_regular_local_artifact')
    h=hashlib.sha256(); n=0
    with Path(folder).open('rb') as stream:
        for part in iter(lambda: stream.read(1024*1024),b''):
            n+=len(part); h.update(part)
    require(n==plan['size'] and h.hexdigest()==plan['sha256'],'restored_bytes_mismatch')
    return 'local_bytes_verified_against_attested_destination_fetch'

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metadata',type=Path)
    parser.add_argument('--restored-bytes',type=Path)
    a=parser.parse_args()
    result={'mode':'offline_dry_run','writes':0,'provider_acceptance':False}
    try:
        view=json.loads(a.metadata.read_text())
        result.update(evaluate(view))
        if a.restored_bytes: result['restored_bytes_check']=restore_check(result,view.get('fetch',{}),a.restored_bytes)
    except (Invalid,ValueError,TypeError,KeyError,OSError,AttributeError) as e:
        result.update(decision='blocked',reason=str(e)); print(json.dumps(result,sort_keys=True)); return 2
    print(json.dumps(result,sort_keys=True)); return 0
if __name__=='__main__': sys.exit(main())
