"""Owner CLI + campaign dispatch seam; never starts compute or opens a socket."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import campaign
import cpu_blender
import transfer_worker


class PinFlow(unittest.TestCase):
    def test_owner_selection_to_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            reg = root / 'profiles'
            reg.mkdir(mode=0o700)
            def cli(*args, ok=True):
                p = subprocess.run([sys.executable, '-B', str(ROOT/'scripts/studio.py'), 'profiles',
                                    '--state-dir', reg, *args], capture_output=True, text=True)
                if ok:
                    self.assertEqual(p.returncode, 0, p.stderr)
                    return json.loads(p.stdout)
                self.assertNotEqual(p.returncode, 0)
            data = (Path(os.environ['PIN_TEST_BLEND']).read_bytes() if 'PIN_TEST_BLEND' in os.environ
                    else b'BLENDER-v430-local-byte-fixture')
            sha = hashlib.sha256(data).hexdigest()
            cli('add', 'account', 'owner')
            for name in ('art', 'other'):
                cli('add', 'resource', name, '--account', 'owner', '--directory', 'assets')
            cli('select', '--compute', 'owner', '--input', 'art')
            registry_bytes = (reg/'profiles.json').read_bytes()
            args = ('pin-object', 'art', 'scene', '--drive-id', 'local_drive_object', '--sha256',
                    sha, '--size', str(len(data)))
            cli(*args)
            cli(*args, ok=False)
            art = cli('selected-pin', 'scene')
            self.assertEqual((reg/'profiles.json').read_bytes(), registry_bytes)
            cli('select', '--input', 'other')
            cli('selected-pin', 'scene', ok=False)
            cli('select', '--input', 'art')
            state = root/'ledger'
            state.mkdir(mode=0o700)
            ledger = state/'campaign.json'
            ledger.write_text(json.dumps(dict(baseline='5', total='1', reserve='.1',
                                              max_observed_debit='0', attempts=[])))
            ledger.chmod(0o600)
            ticket = root/'source.ticket'
            expiry = (datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(minutes=8)).isoformat()
            url = 'https://' + transfer_worker.ATTACHMENT_HOST + '/offline?sr=b&sp=r&sig=offline&se=' + expiry.replace('+00:00','Z')
            ticket.write_text(json.dumps(dict(url=url, drive_id='incorrect')))
            ticket.chmod(0o600)
            request = argparse.Namespace(action='run', recipe='cpu-blender-restore', batch_cap_cu='.3',
                       scene_ticket=ticket, scene_pin='scene', resource_registry=reg)
            with patch.object(campaign, 'sample', side_effect=AssertionError('provider access')):
                with self.assertRaisesRegex(ValueError, 'Drive object'):
                    campaign.execute(state, request)
            self.assertEqual(json.loads(ledger.read_bytes())['attempts'], [])
            ticket.write_text(json.dumps(dict(url=url, drive_id=art['drive_id'])))
            fingerprints = []
            def capture(cmd, **kwargs):
                path = Path(cmd[cmd.index('--input')+1])
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                record, selected = cpu_blender.scene_record(path.read_text())
                self.assertTrue(selected)
                self.assertEqual(set(record), {'url','sha256','size'})
                self.assertEqual((record['sha256'], record['size']), (sha, len(data)))
                script = Path(cmd[cmd.index('--script')+1])
                fingerprints.append((hashlib.sha256(path.read_bytes()).hexdigest(),
                                     hashlib.sha256(script.read_bytes()).hexdigest(),
                                     kwargs['env']['STUDIO_CAMPAIGN_ATTEMPT_ID']))
                cache = root/('cache-' + str(len(fingerprints)))
                cache.mkdir()
                (cache/(sha+'.part')).write_bytes(data)
                with patch.object(transfer_worker,'receive',side_effect=AssertionError('network')):
                    self.assertEqual(transfer_worker.download(record,cache),'committed')
                self.assertEqual((cache/sha).read_bytes(), data)
                lease = state/'compute'/'job.json'
                lease.parent.mkdir(exist_ok=True)
                lease.write_text(json.dumps(dict(campaign_attempt_id=fingerprints[-1][2])))
                # Stop at the execution boundary; no cloud success receipt is manufactured.
                return subprocess.CompletedProcess(cmd, 7)
            with patch.object(campaign,'sample',return_value=dict(balance='5',active=0,rate=0)), \
                 patch.object(campaign.subprocess,'run',side_effect=capture):
                self.assertEqual(campaign.execute(state, request), 7)
            self.assertEqual(json.loads(ledger.read_bytes())['attempts'][0]['scene_pin'],art)
            self.assertNotIn('sig=offline',ledger.read_text())
            self.assertFalse(list(state.rglob('*.ticket')))
            request.action = 'resume'
            request.batch_cap_cu = None
            request.scene_pin = request.resource_registry = None
            cli('pin-object', 'other', 'scene', '--drive-id', 'other_drive_object', '--sha256',
                'a'*64, '--size', '100')
            cli('select', '--input', 'other')
            self.assertEqual(cli('selected-pin', 'scene')['drive_id'], 'other_drive_object')
            ticket.write_text(json.dumps(dict(url=url, drive_id='other_drive_object')))
            with patch.object(campaign, 'sample', side_effect=AssertionError('provider access')):
                with self.assertRaisesRegex(ValueError, 'Drive object'):
                    campaign.execute(state, request)
            ticket.write_text(json.dumps(dict(url=url, drive_id=art['drive_id'])))
            with patch.object(campaign,'sample',return_value=dict(balance='5',active=0,rate=0)), \
                 patch.object(campaign.subprocess,'run',side_effect=capture):
                self.assertEqual(campaign.execute(state,request), 7)
            self.assertEqual(len(fingerprints), 2)
            self.assertEqual(fingerprints[0], fingerprints[1])
            self.assertEqual(len(json.loads(ledger.read_bytes())['attempts']), 1)
            legacy, selected = cpu_blender.scene_record(url)
            self.assertFalse(selected)
            self.assertEqual(legacy['sha256'],cpu_blender.SCENE_SHA)
            old = json.loads(ledger.read_bytes())
            del old['attempts'][0]['scene_pin']
            ledger.write_text(json.dumps(old))
            ticket.write_text(url)
            def legacy_capture(cmd, **kwargs):
                payload = Path(cmd[cmd.index('--input')+1]).read_text()
                self.assertEqual(payload, url)
                self.assertEqual(cpu_blender.scene_record(payload), (legacy, False))
                return subprocess.CompletedProcess(cmd,7)
            with patch.object(campaign,'sample',return_value=dict(balance='5',active=0,rate=0)), \
                 patch.object(campaign.subprocess,'run',side_effect=legacy_capture):
                self.assertEqual(campaign.execute(state,request), 7)
            cli('remove','resource','art')
            cli('add','resource','art','--account','owner','--directory','assets')
            cli('select','--input','art')
            cli('selected-pin','scene',ok=False)
