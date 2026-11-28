// Thin wrapper over the Flagsmith SDK's flag reads.
// In production: const flags = await flagsmith.getEnvironmentFlags();
// Tests pass a stub with the same methods.
export function makeFlags(values) {
  return {
    isFeatureEnabled: (name) => Boolean(values[name]?.enabled ?? values[name]),
    getFeatureValue: (name) => values[name]?.value,
    // A/B tests: records the exposure, like flagsmith.getExperimentFlag(name, identity)
    getExperimentFlag: (name, identity) => ({ value: values[name]?.value ?? 'control' }),
  };
}
