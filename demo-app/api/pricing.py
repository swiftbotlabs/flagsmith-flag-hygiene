"""Pricing service (Python side of acme-shop). Uses the Flagsmith Python SDK flags object."""


def checkout_fee(cart_total, flags):
    if flags.is_feature_enabled("new_checkout"):
        fee = 0
    else:
        fee = 1.5
    return fee


def search_mode(flags):
    return "exact" if flags.is_feature_enabled("legacy_search") else "fuzzy"


def free_shipping_over(flags):
    return flags.get_feature_value("free_shipping_threshold")
