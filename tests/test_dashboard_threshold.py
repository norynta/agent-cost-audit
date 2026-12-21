"""Exercise the dashboard polling code against local fixtures."""
import shutil
import subprocess
import unittest

from agent_cost_audit.proxy import _DASHBOARD_HTML


class SpendThresholdDisplay(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for dashboard JS")
    def test_threshold_and_overage(self):
        script = _DASHBOARD_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        result = subprocess.run(["node", "-"], input="""
const assert = require('node:assert/strict')
const nodes = {}
const document = { getElementById: id => nodes[id] ??= { style:{} } }
const setInterval = () => {}
let stats = {}
const fetch = async () => ({ json: async () => stats })
""" + script + """
setImmediate(async () => {
  for(const [limit, total, label, width] of [
    [0.9, 1, 'Threshold: $0.90 · $0.10 over', '100.0%'],
    [0, 0, 'Threshold: $0.00 · reached', '100.0%'],
    [2, 1, 'Threshold: $2.00', '50.0%'],
    [0.002, 0.0023, 'Threshold: $0.002 · $0.0003 over', '100.0%'],
    [null, 1, 'No threshold configured', '0.0%']
  ]){
    stats = {max_cost_usd:limit,total_cost_usd:total}
    await tick()
    assert.equal(nodes.cap.textContent,label)
    assert.equal(nodes.bar.style.width,width)
  }
})
""", capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
