function legacySearch(items, q) {
  return items.filter((i) => i.name === q);
}

function fuzzySearch(items, q) {
  return items.filter((i) => i.name.toLowerCase().includes(q.toLowerCase()));
}

export function search(items, q, flags) {
  const results = flags.isFeatureEnabled('legacy_search') ? legacySearch(items, q) : fuzzySearch(items, q);
  return results.slice(0, 20);
}

// A/B test "Search box placeholder": control vs example queries.
export function searchPlaceholder(user, flags) {
  if (flags.getExperimentFlag('search_placeholder', user.id).value === 'examples') {
    return 'Try "red shoes" or "summer hat"';
  }
  return 'Search';
}
