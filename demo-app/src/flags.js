// Thin wrapper over the Flagsmith Node SDK's Flags object.
// In production: const flags = await flagsmith.getEnvironmentFlags();
// Tests pass a stub with the same two methods.
export function makeFlags(values) {
  return {
    isFeatureEnabled: (name) => Boolean(values[name]?.enabled ?? values[name]),
    getFeatureValue: (name) => values[name]?.value,
  };
}
