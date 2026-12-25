import { expect, test } from "@playwright/test";

test("Billing edits a compact cart and prints drafts without issuing invoices", async ({ page }, info) => {
  test.skip(process.env.BILLING_PREPARATION_FIXTURE !== "1", "Requires the isolated preparation fixture");
  await page.addInitScript(() => {
    const getWindow = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, "contentWindow")!.get!;
    Object.defineProperty(HTMLIFrameElement.prototype, "contentWindow", {
      configurable: true,
      get() {
        const child = getWindow.call(this) as Window | null;
        if (child && this.srcdoc) {
          child.print = () => {
            const mark = child.document.body.firstElementChild?.textContent ?? "";
            window.sessionStorage.setItem("test-draft-print-mark", mark);
            child.dispatchEvent(new Event("afterprint"));
          };
        }
        return child;
      },
    });
  });
  await page.goto("/login");
  await page.getByPlaceholder("Enter operator ID").fill("staging-cashier");
  await page.getByPlaceholder("Enter passcode").fill("Billing-Staging-2026!");
  await page.getByRole("button", { name: "Access Terminal" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto("/billing");
  const cart = page.getByRole("region", { name: "Cart", exact: true });
  await expect(cart.getByText("0 items", { exact: true })).toBeVisible();
  await expect(page.locator("iframe")).toHaveCount(0);
  await page.getByRole("button", { name: "Walk-In", exact: true }).click();
  await page.getByPlaceholder("Walk-in customer name").fill("Draft buyer");
  await page.getByRole("button", { name: "Add manual item" }).click();
  const add = page.getByRole("form", { name: "Add item" });
  await expect(add.getByLabel("Description")).toBeFocused();
  await add.getByLabel("Description").fill("Draft paper");
  await add.getByRole("spinbutton", { name: "Rate" }).fill("100");
  await add.getByRole("spinbutton", { name: "Quantity" }).fill("2");
  await expect(cart.getByText("0 items", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Save Invoice" })).toBeDisabled();
  await add.getByRole("button", { name: "Add to Cart" }).click();
  await expect(add).toHaveCount(0);
  await expect(cart.getByText("₹236.00", { exact: true }).first()).toBeVisible();
  if (process.env.PRODUCTS_TEST_TOPOLOGY !== "replica") {
    await expect(page.getByRole("alert").filter({ hasText: "Invoice saving requires MongoDB configured as a replica set." })).toBeVisible();
    await expect(page.getByRole("button", { name: "Save Invoice" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "Save Draft" })).toBeEnabled();
    await expect(page.getByRole("button", { name: "Print Draft" })).toBeEnabled();
  }

  await cart.getByRole("button", { name: "Edit Draft paper" }).click();
  const edit = page.getByRole("form", { name: "Edit item" });
  await edit.getByRole("spinbutton", { name: "Quantity" }).fill("3");
  await edit.getByRole("button", { name: "Cancel" }).click();
  await expect(cart.getByRole("row", { name: /Draft paper 2 pcs/ })).toBeVisible();
  await cart.getByRole("button", { name: "Edit Draft paper" }).click();
  await edit.getByRole("spinbutton", { name: "Quantity" }).fill("3");
  await edit.getByRole("button", { name: "Update Item" }).click();
  await expect(cart.getByRole("row", { name: /Draft paper 3 pcs/ })).toBeVisible();

  await expect(page.getByRole("group", { name: "Payment method" }).getByRole("button")).toHaveText(["Cash", "UPI"]);
  await page.getByRole("button", { name: "UPI", exact: true }).click();
  await page.getByRole("button", { name: "Thermal Receipt", exact: true }).click();
  await page.getByRole("button", { name: "Save Draft" }).click();
  const settingsResponse = page.waitForResponse(response => response.url().endsWith("/api/settings"));
  await page.route("**/api/settings", async route => {
    const upstream = await route.fetch();
    const payload = await upstream.json();
    await route.fulfill({
      response: upstream, json: { ...payload, settings: { ...payload.settings, print: { ...payload.settings.print, defaultOutput: "a4" } } },
    });
  });
  await page.reload();
  await settingsResponse;
  await expect(cart.getByRole("row", { name: /Draft paper 3 pcs/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "UPI", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "Thermal Receipt", exact: true })).toHaveAttribute("aria-pressed", "true");

  let issued = 0;
  page.on("request", request => {
    if (/\/api\/(v2\/)?invoices$/.test(request.url()) && request.method() === "POST") issued += 1;
  });
  for (const [label, kind] of [["A4 GST Invoice", "a4"], ["Thermal Receipt", "thermal"]]) {
    await page.evaluate(() => sessionStorage.removeItem("test-draft-print-mark"));
    await page.getByRole("button", { name: label, exact: true }).click();
    const rendered = page.waitForResponse(response => response.url().endsWith(`/templates/billing/preview?template_type=${kind}`));
    await page.getByRole("button", { name: "Print Draft" }).click();
    const response = await rendered;
    expect(response.ok()).toBe(true);
    const { html } = await response.json();
    expect(html).toContain("Draft paper");
    expect(html).toContain("354.00");
    expect(html).not.toContain("Historical line amounts");
    await expect.poll(() => page.evaluate(() => sessionStorage.getItem("test-draft-print-mark")))
      .toBe("DRAFT — NOT A TAX INVOICE");
    await expect(cart.getByRole("row", { name: /Draft paper 3 pcs/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Print Draft" })).toBeEnabled();
  }
  expect(issued).toBe(0);
  await page.screenshot({ path: info.outputPath("billing-cart.png") });
  await page.setViewportSize({ width: 860, height: 760 });
  await expect(page.getByRole("button", { name: "Save Invoice" })).toBeInViewport();
  await cart.getByRole("button", { name: "Remove Draft paper" }).click();
  await expect(cart.getByText("Your cart is empty.")).toBeVisible();
});

test("the catalog scrolls independently and opens one focused item editor", async ({ page }, info) => {
  test.skip(process.env.BILLING_PREPARATION_FIXTURE !== "1", "Requires the isolated preparation fixture");
  await page.route("**/api/products?*", route => route.fulfill({
    json: Array.from({ length: 35 }, (_, index) => ({
      id: `fixture-${index + 1}`, code: `P${String(index + 1).padStart(4, "0")}`,
      name: index === 0 ? "Paper pouch 18 × 33 cm" : `Packing supply ${index + 1}`,
      hsn: "4819", stock: 120, unit: "bdl", price: 7.8, gst_rate: 18,
    })),
  }));
  await page.goto("/login");
  await page.getByPlaceholder("Enter operator ID").fill("staging-cashier");
  await page.getByPlaceholder("Enter passcode").fill("Billing-Staging-2026!");
  await page.getByRole("button", { name: "Access Terminal" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto("/billing");
  const products = page.getByRole("region", { name: "Products", exact: true });
  const cart = page.getByRole("region", { name: "Cart", exact: true });
  const search = page.getByRole("searchbox", { name: "Search products by code, name, or HSN" });
  const footer = cart.getByRole("button", { name: "Save Invoice" });
  await expect(products.getByRole("row")).toHaveCount(36);
  await expect(products.getByRole("tab")).toHaveCount(0);
  const before = await footer.boundingBox();
  const catalog = products.getByRole("table");
  await catalog.evaluate(table => { table.parentElement!.scrollTop = 450; });
  await expect.poll(() => catalog.evaluate(table => table.parentElement!.scrollTop)).toBeGreaterThan(0);
  await expect(search).toBeInViewport();
  expect(await footer.boundingBox()).toEqual(before);
  await catalog.evaluate(table => { table.parentElement!.scrollTop = 0; });

  await search.fill("Packing supply");
  await search.press("Enter");
  await expect(cart.getByRole("form", { name: "Add item" })).toHaveCount(0);
  await search.clear();
  await products.getByRole("button", { name: "Add Paper pouch 18 × 33 cm", exact: true }).click();
  const editor = cart.getByRole("form", { name: "Add item" });
  await expect(editor.getByRole("spinbutton", { name: "Quantity" })).toBeFocused();
  await editor.getByRole("spinbutton", { name: "Quantity" }).fill("100");
  await page.screenshot({ path: info.outputPath("billing-catalog-and-cart.png") });
  await editor.getByRole("button", { name: "Add to Cart" }).click();
  await expect(editor).toHaveCount(0);
  await expect(search).toBeFocused();
  await expect(cart.getByRole("row", { name: /Paper pouch.*100 bdl/ })).toBeVisible();
});

test("a cashier can prepare pricing with the live calculator while installation actions stay gated", async ({ page }, info) => {
  test.skip(process.env.BILLING_PREPARATION_FIXTURE !== "1", "Requires the isolated preparation fixture");
  await page.route(/https:\/\/(fonts\.googleapis|fonts\.gstatic)\.com\/.*/, route => route.abort());
  await page.goto("/login");
  await page.getByPlaceholder("Enter operator ID").fill("staging-cashier");
  await page.getByPlaceholder("Enter passcode").fill("Billing-Staging-2026!");
  await page.getByRole("button", { name: "Access Terminal" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto("/settings");
  await page.getByRole("button", { name: "Billing & Pricing", exact: true }).click();
  await expect(page.getByText("Installation readiness", { exact: true })).toBeVisible();
  await expect(page.getByText(/No baseline pricing and calculation policy is installed/)).toBeVisible();
  const standaloneNotice = page.getByText(/MongoDB is running standalone/);
  if (process.env.PRODUCTS_TEST_TOPOLOGY === "replica") {
    await expect(standaloneNotice).toHaveCount(0);
  } else {
    await expect(standaloneNotice).toBeVisible();
  }
  await page.getByRole("button", { name: "Start preparation draft" }).click();
  await page.getByRole("button", { name: "Add profile" }).click();
  await page.getByLabel("Profile name 1").fill("Local market");
  await page.getByLabel("Filter products for rate assignment").fill("sample");
  await page.getByText("Set one rate for filtered products", { exact: true }).click();
  await page.getByLabel("Bulk amount").fill("88");
  await page.getByRole("button", { name: "Apply to 2 products" }).click();
  await page.getByLabel("Default pricing profile").selectOption({ label: "Local market" });
  await page.getByLabel("Pre-tax line discount method").selectOption("pre_tax_percentage");
  await page.getByLabel("Line discount (%)").fill("10");
  await page.getByRole("combobox", { name: "Test product", exact: true }).selectOption({ label: "Sample tea" });
  await page.getByLabel("Test quantity").fill("10");
  await page.getByLabel("Test pricing profile").selectOption({ label: "Local market" });
  await page.getByRole("button", { name: "Preview test invoice" }).click();
  await expect(page.getByText("₹934.56 payable")).toBeVisible();
  await expect(page.getByRole("button", { name: /Approve|Activate/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Save draft", exact: true }).click();
  await expect(page.getByText("Preparation draft saved in this tab.")).toBeVisible();
  await page.getByRole("region", { name: "Test a bill" }).screenshot({ path: info.outputPath("sample-calculation.png") });
  const token = await page.evaluate(() => localStorage.getItem("shopmanager_token"));
  const protectedWrite = await page.request.put("/api/v2/billing/pricing/drafts/00000000-0000-0000-0000-000000000001",
    { headers: { Authorization: `Bearer ${token}` }, data: {} });
  expect([404, 405]).toContain(protectedWrite.status());
  await page.reload();
  await page.getByRole("button", { name: "Billing & Pricing", exact: true }).click();
  await expect(page.getByLabel("Profile name 1")).toHaveValue("Local market");
  await expect(page.getByLabel("Line discount (%)")).toHaveValue("10");
  await page.setViewportSize({ width: 430, height: 900 });
  await expect(page.getByLabel("Settings section")).toHaveValue("pricing");
  const panel = page.getByLabel("Pricing configuration");
  await expect.poll(() => panel.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
  await page.screenshot({ path: info.outputPath("preparation-mobile.png") });
});
