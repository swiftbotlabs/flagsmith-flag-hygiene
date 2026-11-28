import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "api"))
import pricing  # noqa: E402


class Flags:
    """Stub of the Flagsmith Python SDK Flags object (Production values)."""

    values = {
        "new_checkout": (True, None),
        "legacy_search": (False, None),
        "free_shipping_threshold": (True, 50),
    }

    def is_feature_enabled(self, name):
        return self.values[name][0]

    def get_feature_value(self, name):
        return self.values[name][1]


class PricingTest(unittest.TestCase):
    def test_fee(self):
        self.assertEqual(pricing.checkout_fee(10, Flags()), 0)

    def test_search_mode(self):
        self.assertEqual(pricing.search_mode(Flags()), "fuzzy")

    def test_button_label(self):
        class Client:
            def get_experiment_flag(self, name, identifier):
                return type("F", (), {"value": "control"})()
        self.assertIn(pricing.checkout_button_label(Client(), "u1"), ("Buy now", "Checkout"))

    def test_shipping(self):
        self.assertEqual(pricing.free_shipping_over(Flags()), 50)


if __name__ == "__main__":
    unittest.main()
