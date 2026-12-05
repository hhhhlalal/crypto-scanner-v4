from pathlib import Path
import unittest

from futures_demo.baseline_report import diagnose
from futures_demo.binance_preview import Reject


class BaselineReportTests(unittest.TestCase):
    def raw(self):
        return (Path(__file__).resolve().parents[1]/'reports'/'baseline_10_reference.csv').read_bytes()

    def test_reference_cost_and_equity_reconciliation(self):
        r = diagnose(self.raw())
        self.assertEqual((r['closed'], r['wins'], r['losses']), (10, 6, 4))
        self.assertAlmostEqual(float(r['net_usdt']), .932945676955073)
        self.assertEqual(r['recorded_tp1_terminal'], 3)
        self.assertEqual(r['recorded_partial_then_be'], 1)
        self.assertEqual(r['losing_time_exits'], 3)
        self.assertEqual(r['losing_sl_exits'], 1)
        self.assertFalse(r['experimental_target']['achieved'])
        self.assertIsNone(r['unfilled_setups'])
        self.assertIsNone(r['net_pnl_per_setup'])
        self.assertTrue(all(t['entry_provenance'].startswith('simulation') for t in r['trades']))
        self.assertTrue(all(t['tp_final'] is None for t in r['trades']))

    def test_invalid_cost_identity_is_not_silently_accepted(self):
        raw = self.raw().replace(b'0.7173872170786285', b'9.7173872170786285')
        with self.assertRaises(Reject):
            diagnose(raw)

    def test_overlap_violates_single_active_constraint(self):
        raw = self.raw().replace(b'2026-06-02T16:45:00+00:00', b'2026-06-02T12:45:00+00:00')
        with self.assertRaises(Reject):
            diagnose(raw)


if __name__ == '__main__':
    unittest.main()
