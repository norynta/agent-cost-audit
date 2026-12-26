"""Check the exact budget step in the copyable workflow and the inquiry paths."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


class BuyerTools(unittest.TestCase):
    def test_budget_check(self):
        workflow = (ROOT / "examples/agent-budget.yml").read_text()
        script = textwrap.dedent(workflow.split("<<'PY'\n")[1].rsplit("\n          PY", 1)[0])
        for spend, limit, expected in [
            ("113", "120", True), ("113", "113", True), ("113", "110", False),
            ("", "120", False), ("NaN", "120", False), ("0", "-1", False),
            ("113", "Infinity", False),
        ]:
            with self.subTest(spend=spend, limit=limit):
                result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                        env=dict(os.environ, SPEND=spend, LIMIT_USD=limit))
                self.assertEqual(result.returncode == 0, expected, result.stderr)

    def test_offer_placement_codes(self):
        from html import unescape
        for page, slot in [("README.md", "readme-v1"), ("index.html", "demo-v1")]:
            link = ("https://norynta.com/pilots/agent-cost-audit/?utm_source=github"
                    "&utm_medium=referral&utm_campaign=agent-cost-audit&utm_content=" + slot)
            self.assertEqual(unescape((ROOT / page).read_text()).count(link), 1)

    def test_scope_links_and_no_uploads(self):
        for path, source in [("index.html", "demo"), ("reconcile.html", "invoice"),
                             ("README.md", "repo")]:
            self.assertIn("scope.html?from=" + source, (ROOT / path).read_text())
        html = (ROOT / "scope.html").read_text()
        self.assertIn("connect-src 'none'", html)
        self.assertIn("form-action 'none'", html)
        self.assertIn("mailto:zach@norynta.com?", html)
        self.assertIn("https://buy.stripe.com/00w28rdrP85h8mSaoC8Vi09", html)
        self.assertIn("https://buy.stripe.com/aFadR93Rf1GT9qW1S68Vi08", html)
        for forbidden in ["<textarea", "<form", "fetch(", "localStorage"]:
            self.assertNotIn(forbidden, html)

    def test_scoped_business_checkout(self):
        page = (ROOT / "scope.html").read_text()
        self.assertLess(page.index('id="draft"'), page.index('id="pay"'))
        self.assertIn('aria-describedby="terms"', page)
        self.assertIn("confirmed pilot scope and cancellation terms", page)
        self.assertIn("renews at $499 per month", page)
        self.assertIn("confirmed audit scope and timing", page)
        self.assertIn("$999 fee covers one audit", page)
        # If the script cannot select the product, do not default to the wrong link.
        self.assertNotIn("buy.stripe.com", page.split("<script>")[0])
        self.assertIn('<div id="payment" class="payment" hidden>', page)
        self.assertIn('scope.html?from=repo&offer=pilot', (ROOT / "README.md").read_text())

    def test_first_outcome_instructions(self):
        text = (ROOT / "README.md").read_text()
        self.assertNotIn("NORYNTA_KEY=nrt_", text)
        self.assertIn("X-Norynta-Trace-Id: job-1042", text)
        self.assertIn('agent-cost-audit outcome job-1042 "$result"', text)
        self.assertIn("https://runtime.norynta.com/docs?utm_source=github-readme", text)
        self.assertIn("https://runtime.norynta.com/demo?utm_source=github-readme", text)
