import contextlib
import io
from pathlib import Path
import runpy
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
initialize = runpy.run_path(str(ROOT / 'scripts/init-docker-env.py'))['initialize']


class DockerEnvTests(unittest.TestCase):
    def test_first_run_and_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.docker.env.example').write_bytes((ROOT / '.docker.env.example').read_bytes())
            target = root / '.docker.env'
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                initialize(root)
                first = target.read_bytes()
                initialize(root)
            self.assertEqual(first, target.read_bytes())
            fields = dict(line.split('=', 1) for line in target.read_text().splitlines() if '=' in line)
            self.assertNotEqual(fields['HARNESS_TOKEN'], fields['CREDENTIAL_KEY'])
            for name in ('HARNESS_TOKEN', 'CREDENTIAL_KEY'):
                self.assertGreaterEqual(len(fields[name]), 24)
                self.assertNotIn(fields[name], output.getvalue())

    def test_existing_invalid_file_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / '.docker.env'
            target.write_bytes(b'HARNESS_TOKEN=short\n')
            with self.assertRaises(SystemExit):
                initialize(root)
            self.assertEqual(target.read_bytes(), b'HARNESS_TOKEN=short\n')
