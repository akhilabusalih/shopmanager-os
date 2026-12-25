import type { Page } from '@playwright/test';
import { expect } from '@playwright/test';

export async function enterCatalogItem(page: Page, search: string, quantity = '1') {
  const field = page.getByRole('searchbox', { name: 'Search products by code, name, or HSN' });
  await field.fill(search);
  await expect(page.getByRole('region', { name: 'Products', exact: true }).getByRole('button', { name: /^Add / })
    .filter({ hasText: /^Add$/ }).first()).toBeEnabled();
  await field.press('Enter');
  const editor = page.getByRole('form', { name: 'Add item' });
  const qty = editor.getByRole('spinbutton', { name: 'Quantity' });
  await expect(qty).toBeFocused();
  await qty.fill(quantity);
  await editor.getByRole('button', { name: 'Add to Cart' }).click();
  await expect(editor).toHaveCount(0);
}
