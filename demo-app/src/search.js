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
