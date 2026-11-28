export function shippingCost(total, flags) {
  const threshold = flags.getFeatureValue('free_shipping_threshold') ?? 75;
  return total >= threshold ? 0 : 4.99;
}
