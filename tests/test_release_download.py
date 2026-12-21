"""Check the published v0.4.0 wheel without executing it or accessing the network."""
from email import message_from_bytes
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "downloads" / "0.4.0"
FILE = "agent_cost_audit-0.4.0-py3-none-any.whl"
DIGEST = "d1e3959740b3bc493594084165ff636dd935a4f50cf11fc1cdfd80ee8cdd30e0"


class ReleaseDownload(TestCase):
    def test_pinned_download(self):
        self.assertEqual(sha256((RELEASE / FILE).read_bytes()).hexdigest(), DIGEST)
        self.assertEqual((RELEASE / "SHA256SUMS").read_text().split(), [DIGEST, FILE])
        url = f"https://norynta.github.io/agent-cost-audit/downloads/0.4.0/{FILE}#sha256={DIGEST}"
        self.assertIn(f'python -m pip install --no-index --no-deps "{url}"', (ROOT / "README.md").read_text())

    def test_wheel_metadata(self):
        with ZipFile(RELEASE / FILE) as wheel:
            self.assertIsNone(wheel.testzip())
            directory = "agent_cost_audit-0.4.0.dist-info/"
            meta = message_from_bytes(wheel.read(directory + "METADATA"))
            self.assertEqual((meta["Name"], meta["Version"]), ("agent-cost-audit", "0.4.0"))
            self.assertFalse(meta.get_all("Requires-Dist"))
            self.assertIn("agent_cost_audit/data/synthetic_otel_7d.jsonl", wheel.namelist())
            self.assertEqual(wheel.read(directory + "entry_points.txt").strip(),
                             b"[console_scripts]\nagent-cost-audit = agent_cost_audit.cli:main")
