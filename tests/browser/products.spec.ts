import { expect, test } from "@playwright/test";

import { enterCatalogItem } from "./billing-cart-fixture";

test("manage products and find them in Billing by short code", async ({ page }) => {
  const topology = process.env.PRODUCTS_TEST_TOPOLOGY;
  test.skip(!topology, "Requires an isolated Products database");

  await page.goto("/login");
  await page.getByPlaceholder("Enter operator ID").fill("staging-cashier");
  await page.getByPlaceholder("Enter passcode").fill("Billing-Staging-2026!");
  await page.getByRole("button", { name: "Access Terminal" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto("/products");

  await page.getByRole("button", { name: "Add Product" }).click();
  await expect(page.getByRole("columnheader", { name: "Stock Qty" })).toHaveCount(0);
  await expect(page.getByLabel("Stock Quantity")).toHaveCount(0);
  expect((await page.getByLabel("Base Price").boundingBox())?.y).toEqual((await page.getByLabel("GST Rate (%)").boundingBox())?.y);
  await page.getByLabel("Product Name").fill("Test packaging pouch");
  await page.getByLabel("Description", { exact: true }).fill("Test product details");
  await page.getByLabel("HSN Code").fill("4819");
  await page.getByLabel("Category").fill("Packaging");
  await page.getByLabel("Unit", { exact: true }).fill("bdl");
  await page.getByLabel("GST Rate (%)").fill("12");
  await page.getByRole("button", { name: "Save Product" }).click();

  const row = page.getByRole("row", { name: /Test packaging pouch/ });
  const codeCell = row.getByRole("cell").first();
  await expect(codeCell).toHaveText(/^[A-Z0-9]{5}$/);
  const code = (await codeCell.innerText()).trim();
  for (const name of ["Edit", "Delete"]) {
    await expect(row.getByRole("button", { name })).toBeVisible();
    await expect(row.getByRole("button", { name })).toHaveCSS("opacity", "1");
  }
  await row.getByText("Test packaging pouch").click();
  await expect(page.getByRole("heading", { name: "Product Details" })).toBeVisible();
  await expect(page.getByLabel("Description", { exact: true })).toHaveValue("Test product details");
  await row.getByRole("button", { name: "Edit" }).click();
  await page.getByLabel("Base Price").fill("1560");
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(row.getByRole("cell", { name: "0.00", exact: true })).toBeVisible();

  await row.getByRole("button", { name: "Edit" }).click();
  await page.getByLabel("Base Price").fill("7800");
  await page.getByRole("button", { name: "Update Product" }).click();
  await expect(row.getByRole("cell", { name: "7800.00", exact: true })).toBeVisible();
  await expect(codeCell).toHaveText(code);
  const search = page.getByPlaceholder("Search by name, code, or HSN…");
  await search.fill("OTHER");
  await expect(row).toHaveCount(0);
  await search.fill(code.toLowerCase());
  await expect(row).toBeVisible();
  await page.goto("/billing");
  await expect(page.getByRole("columnheader", { name: "Stock", exact: true })).toHaveCount(0);
  await enterCatalogItem(page, code.toLowerCase(), "3");
  await expect(page.getByRole("region", { name: "Cart", exact: true }).getByRole("row", { name: /Test packaging pouch.*3 bdl/ })).toBeVisible();
  if (topology === "replica") {
    await page.getByRole("button", { name: "Walk-In", exact: true }).click();
    await page.getByPlaceholder("Walk-in customer name").fill("Catalog customer");
    const response = page.waitForResponse(reply => reply.url().endsWith("/api/invoices") && reply.request().method() === "POST");
    await page.getByRole("button", { name: "Save Invoice", exact: true }).click();
    const issued = await response;
    expect(issued.status()).toBe(201);
    const invoice = await issued.json();
    expect(invoice.items[0].qty).toBe(3);
    const token = await page.evaluate(() => localStorage.getItem("shopmanager_token"));
    const headers = { Authorization: `Bearer ${token}` };
    const product = await page.request.get(`/api/products/${invoice.items[0].product_id}`, { headers });
    expect((await product.json()).stock).toBe(0);
    const cancelled = await page.request.post(`/api/invoices/${invoice.id}/cancel`, { headers });
    expect(cancelled.ok()).toBe(true);
    const afterCancel = await page.request.get(`/api/products/${invoice.items[0].product_id}`, { headers });
    expect((await afterCancel.json()).stock).toBe(0);
  }

  await page.goto("/products");
  page.once("dialog", dialog => dialog.dismiss());
  await row.getByRole("button", { name: "Delete" }).click();
  await expect(row).toBeVisible();
  page.once("dialog", dialog => dialog.accept());
  await row.getByRole("button", { name: "Delete" }).click();
  await expect(row).toHaveCount(0);
});
