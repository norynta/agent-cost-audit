import tempfile
import unittest
from pathlib import Path

from agent_cost_audit import (
    AuditSummary,
    get_sample_trace_path,
    main,
    render_badge_svg,
)


class TestShareBadge(unittest.TestCase):
    def test_render_badge_svg_shows_monthly_recoverable_and_escapes_xml(self):
        summary = AuditSummary(
            source_format="jsonl",
            window_days=7,
            audit_fee_usd=999.0,
            total_records=10,
            total_sessions=2,
            total_spend_usd=100.0,
            recoverable_waste_usd=50.0,
            annualized_spend_usd=5200.0,
            annualized_recoverable_usd=2400.0,
            passes_3x_fee_bar=True,
            breakdown={},
            top_offenders=[],
            notes=[],
        )
        svg = render_badge_svg(summary, label="Acme <AI> & Co")
        self.assertTrue(svg.startswith("<svg "))
        self.assertIn("Acme &lt;AI&gt; &amp; Co", svg)
        self.assertIn("$200/mo recoverable", svg)

    def test_render_badge_svg_zero_waste_fallback(self):
        summary = AuditSummary(
            source_format="jsonl",
            window_days=7,
            audit_fee_usd=999.0,
            total_records=5,
            total_sessions=1,
            total_spend_usd=10.0,
            recoverable_waste_usd=0.0,
            annualized_spend_usd=520.0,
            annualized_recoverable_usd=0.0,
            passes_3x_fee_bar=False,
            breakdown={},
            top_offenders=[],
            notes=[],
        )
        svg = render_badge_svg(summary)
        self.assertIn("Norynta Runtime", svg)
        self.assertIn("Spend Guard Verified", svg)

    def test_cli_demo_out_badge_writes_svg(self):
        with tempfile.TemporaryDirectory() as tmp:
            badge_path = Path(tmp) / "audit-badge.svg"
            rc = main(["demo", "--out-badge", str(badge_path), "--out-md", str(Path(tmp) / "r.md")])
            self.assertEqual(rc, 0)
            content = badge_path.read_text(encoding="utf-8")
            self.assertIn("<svg ", content)
            self.assertIn("recoverable", content)

    def test_reconcile_html_has_aggregate_share_controls_without_uploads(self):
        page = (Path(__file__).resolve().parents[1] / "reconcile.html").read_text(encoding="utf-8")
        self.assertIn('id="copy-summary"', page)
        self.assertIn('id="share-x"', page)
        self.assertIn("https://x.com/intent/tweet", page)
        self.assertIn("connect-src 'none'", page)
        self.assertTrue(get_sample_trace_path().is_file())

    def test_index_html_has_viral_badge_download_and_share_controls(self):
        page = (Path(__file__).resolve().parents[1] / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="btn-download-badge"', page)
        self.assertIn('id="btn-share-x"', page)
        self.assertIn("function renderBadgeSvg(", page)
        self.assertIn("./scope.html?from=demo", page)
        self.assertNotIn("buy.stripe.com", page)


if __name__ == "__main__":
    unittest.main()
