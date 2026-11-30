from pathlib import Path
import unittest
from scripts import equity_breadth_trial as model


class BreadthTrialTests(unittest.TestCase):
    def test_remove_self_minimum_and_ties(self):
        self.assertEqual(
            model.other_breadth(
                [True, False, None, True], [31, 31, 30, 30], [16, 16, 15, 29]
            ),
            [False, True, False, None],
        )

    def test_future_prices_do_not_change_earlier_results(self):
        days = [f"day{i:03}" for i in range(170)]
        prices = [100 + i % 9 + i * 0.04 for i in range(170)]
        idx = [100 + i / 5 for i in range(170)]
        breadth = [i % 2 == 0 for i in range(170)]
        reference = model.samples(prices, idx, breadth, days)
        changed = model.samples(prices[:149] + [1] * 21, idx, breadth, days)
        self.assertGreater(len(reference), 30)
        self.assertEqual(
            {k: v for k, v in reference.items() if k < days[148]},
            {k: v for k, v in changed.items() if k < days[148]},
        )
        # Changing the outcome on the step after a signal can change the score, never its probability.
        row = reference[days[148]]
        alt = changed[days[148]]
        self.assertGreater(prices[149], prices[148])
        self.assertAlmostEqual(row[2] ** 0.5 + alt[2] ** 0.5, 1.0)

    def test_all_markets_and_alternate_source_replayed(self):
        results = model.run(Path(__file__).resolve().parents[1])
        self.assertEqual(len(results), 6)
        for r in results:
            self.assertGreater(r["n"], 200)
            self.assertEqual(len(r["mean"]), 6)
            self.assertGreater(r["observations"], r["n"])
