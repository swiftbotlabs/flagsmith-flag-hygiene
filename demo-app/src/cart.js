// A/B test "Checkout button copy": control vs "Buy now".
export function checkoutButtonLabel(user, flags) {
  return flags.getExperimentFlag('checkout_cta', user.id).value === 'buy_now' ? 'Buy now' : 'Checkout';
}
