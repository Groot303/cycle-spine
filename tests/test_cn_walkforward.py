import unittest
from cn_strategies_v2 import regime
from cn_walkforward_lab import metrics


class WalkforwardTests(unittest.TestCase):
    def test_market_requires_breadth_and_index_confirmation(self):
        self.assertEqual(regime(.60, 2), "green")
        self.assertEqual(regime(.40, 2), "yellow")
        self.assertEqual(regime(.20, 3), "red")

    def test_drawdown_includes_starting_capital(self):
        result = metrics([100, 90, 99], [-10, 9])
        self.assertAlmostEqual(result["max_drawdown"], .1)
        self.assertAlmostEqual(result["payoff"], .9)
        self.assertEqual(result["trades"], 2)
