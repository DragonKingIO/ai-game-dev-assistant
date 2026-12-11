"""The owner's official Google acknowledgement is sufficient to continue."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from drive_consent import mount


class AutoConsentTests(unittest.TestCase):
    def test_observed_google_consent_forwards_enter_without_second_click(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            lease = state / ("studio-" + "a" * 32)
            lease.mkdir()
            code = (
                "import pathlib,sys\n"
                f"p=pathlib.Path({str(lease)!r})\n"
                "p.joinpath('drive-authorization.url').write_text('https://accounts.google.com/fixture\\n')\n"
                "print('Google Drive Authorization needed', flush=True)\n"
                "p.joinpath('drive-consent-observed').write_text("
                "'{\"lease\":\"studio-' + 'a' * 32 + '\",\"observed\":true}')\n"
                "assert sys.stdin.readline() == '\\n'\n"
            )
            reply = mount([sys.executable, "-c", code], os.environ, lease, 4)
            self.assertEqual(reply.returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
