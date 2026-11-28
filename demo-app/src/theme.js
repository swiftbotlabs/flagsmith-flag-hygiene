export function theme(flags) {
  return flags.isFeatureEnabled('dark_mode') ? 'dark' : 'light';
}
