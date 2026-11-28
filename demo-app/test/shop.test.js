import { test } from 'node:test';
import assert from 'node:assert/strict';
import { makeFlags } from '../src/flags.js';
import { checkout } from '../src/checkout.js';
import { search } from '../src/search.js';
import { shippingCost } from '../src/shipping.js';
import { recommend } from '../src/recommendations.js';
import { checkoutButtonLabel } from '../src/cart.js';

// What Flagsmith serves in Production today.
const flags = makeFlags({
  new_checkout: true,
  legacy_search: false,
  free_shipping_threshold: { enabled: true, value: 50 },
  recommendations_v2: false,
});

test('checkout is one page', () => {
  assert.equal(checkout({ total: 20 }, flags).steps, 1);
});

test('search is fuzzy', () => {
  const items = [{ name: 'Red Shoe' }, { name: 'Blue Hat' }];
  assert.deepEqual(search(items, 'shoe', flags), [{ name: 'Red Shoe' }]);
});

test('free shipping from 50', () => {
  assert.equal(shippingCost(50, flags), 0);
  assert.equal(shippingCost(49, flags), 4.99);
});

test('recommendations answer', () => {
  assert.ok(recommend({ id: 1 }, flags).items.length > 0);
});

test('checkout button has a label', () => {
  assert.ok(['Buy now', 'Checkout'].includes(checkoutButtonLabel({ id: 'u1' }, flags)));
});
