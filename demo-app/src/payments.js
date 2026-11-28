export function cardPaymentsOpen(flags) {
  // kill switch: keep forever
  return flags.isFeatureEnabled('payments_kill_switch');
}
