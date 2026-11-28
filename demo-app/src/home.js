export function homeTiles(flags) {
  const tiles = ['deals', 'new-in'];
  if (flags.isFeatureEnabled('gift_cards')) tiles.push('gift-cards');
  return tiles;
}
