export function onePageCheckout(cart) {
  return { steps: 1, total: cart.total };
}

export function legacyCheckout(cart) {
  return { steps: 3, total: cart.total };
}

export function checkout(cart, flags) {
  if (flags.isFeatureEnabled('new_checkout')) {
    // one-page checkout shipped in Q2
    return onePageCheckout(cart);
  } else {
    return legacyCheckout(cart);
  }
}
