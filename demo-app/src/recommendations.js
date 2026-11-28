export function recommend(user, flags) {
  if (flags.isFeatureEnabled('recommendations_v2')) {
    return { model: 'v2', items: ['sku-9', 'sku-4'] };
  }
  return { model: 'v1', items: ['sku-1'] };
}
