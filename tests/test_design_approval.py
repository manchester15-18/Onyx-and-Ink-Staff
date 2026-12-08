import tempfile
import unittest
from pathlib import Path
from PIL import Image
from staff.design_approval import (
    approve_design, reject_design, revoke_approval, list_approvals, get_references,
    is_approved, reference_notation, qc_gate, batch_qc,
)
from staff.design_learning import critique_design

class DesignApprovalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name); (self.root / "work").mkdir()
        self.src = self.root / "work" / "d.png"
        Image.new("RGB", (1024, 1024), (0, 0, 0)).save(self.src)
    def tearDown(self):
        self.tmp.cleanup()
    def _pass_critique(self, product="keychain"):
        return critique_design(self.root, self.src, product, "pass", "Good.", "", text_found=False, agent="Donald")
    def test_approve_reference_and_list(self):
        self._pass_critique()
        r = approve_design(self.root, self.src, "keychain", approver="Donald", agent="Avery", notation="Standard: round, diamond, blank, no text.", as_reference=True)
        self.assertEqual(r["status"], "reference")
        self.assertTrue(r["reference"])
        self.assertTrue(is_approved(self.root, self.src))
        refs = get_references(self.root, "keychain")
        self.assertEqual(len(refs), 1)
        self.assertIn("diamond", reference_notation(self.root, "keychain"))
    def test_rejected_is_never_reference(self):
        r = reject_design(self.root, self.src, "shirt", notes="LAMON label.")
        self.assertEqual(r["status"], "rejected")
        self.assertFalse(r["reference"])
        self.assertEqual(get_references(self.root, "shirt"), [])
        self.assertFalse(is_approved(self.root, self.src))
    def test_revoke_clears_reference_but_keeps_record(self):
        self._pass_critique()
        approve_design(self.root, self.src, "keychain", approver="Donald", agent="Avery", as_reference=True)
        revoke_approval(self.root, self.src, approver="James", notes="Standard changed.")
        self.assertEqual(get_references(self.root, "keychain"), [])
        self.assertEqual(list_approvals(self.root, status="revoked")[0]["status"], "revoked")
    def test_qc_gate_blocks_approval_without_critique(self):
        # Nov 6 QC gate: no recorded critique, no approval — claim alone is not enough.
        passed, checks = qc_gate(self.root, self.src, product="keychain")
        self.assertFalse(passed)
        with self.assertRaises(ValueError):
            approve_design(self.root, self.src, "keychain", approver="Donald", agent="Avery")
        self.assertFalse(is_approved(self.root, self.src))
    def test_qc_gate_blocks_approval_on_partial_or_text(self):
        critique_design(self.root, self.src, "keychain", "partial", "Good.", "Small text.", text_found=True, agent="Donald")
        passed, _ = qc_gate(self.root, self.src, product="keychain")
        self.assertFalse(passed)
        with self.assertRaises(ValueError):
            approve_design(self.root, self.src, "keychain", approver="Donald", agent="Avery")
    def test_qc_gate_blocks_self_approval(self):
        self._pass_critique()
        with self.assertRaises(ValueError):
            approve_design(self.root, self.src, "keychain", approver="Avery", agent="Avery")
    def test_qc_gate_passes_with_pass_critique(self):
        self._pass_critique()
        passed, checks = qc_gate(self.root, self.src, product="keychain")
        self.assertTrue(passed)
        r = approve_design(self.root, self.src, "keychain", approver="Donald", agent="Avery")
        self.assertEqual(r["status"], "approved")
    def test_batch_qc_reports_per_file(self):
        self._pass_critique()
        other = self.root / "work" / "e.png"
        Image.new("RGB", (1024, 1024), (255, 255, 255)).save(other)
        results = batch_qc(self.root, self.root / "work", product="keychain")
        by_name = {Path(r["image"]).name: r for r in results}
        self.assertTrue(by_name["d.png"]["passed"])
        self.assertFalse(by_name["e.png"]["passed"])
    def test_bad_status_rejected(self):
        from staff.design_approval import set_approval
        with self.assertRaises(ValueError):
            set_approval(self.root, self.src, "keychain", "gold")
    def test_reference_notation_empty_without_references(self):
        self.assertEqual(reference_notation(self.root, "puzzle"), "")

if __name__ == "__main__":
    unittest.main()
