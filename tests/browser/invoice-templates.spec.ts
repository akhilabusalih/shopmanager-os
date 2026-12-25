import { expect, test, type Page } from "@playwright/test";
import { writeFile } from "node:fs/promises";

const fixture = process.env.TEMPLATE_FIXTURE === "1";
const invoice = process.env.TEMPLATE_INVOICE_ID ?? "";
const formats = ["a4", "thermal"] as const;
const title = { a4: "A4 GST Invoice Template", thermal: "Thermal Receipt Template" };

async function login(page: Page, username: string) {
  await page.goto("/login");
  await page.getByPlaceholder("Enter operator ID").fill(username);
  await page.getByPlaceholder("Enter passcode").fill("Billing-Staging-2026!");
  await page.getByRole("button", { name: "Access Terminal" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  return { Authorization: `Bearer ${await page.evaluate(() => localStorage.getItem("shopmanager_token"))}` };
}

async function openTemplates(page: Page) {
  await page.goto("/settings");
  await page.getByRole("button", { name: "Invoice Templates", exact: true }).click();
}

test("CraftMyPDF sample preview opens the returned PDF in the existing settings", async ({ page }) => {
  test.skip(!fixture || process.env.TEMPLATE_RESTART === "1", "Requires an isolated template fixture.");
  await login(page, "staging-owner");
  await page.route("**/api/templates/manage/a4", async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), craftmypdf_sample_ready: true } });
  });
  let requests = 0;
  await page.route("**/api/templates/manage/a4/craftmypdf-sample", async route => {
    requests += 1;
    expect(route.request().method()).toBe("POST");
    expect(route.request().postData()).toBeNull();
    await route.fulfill({ contentType: "application/pdf", body: "%PDF-1.7\nsynthetic transport fixture" });
  });
  await openTemplates(page);
  await page.getByRole("button", { name: "Preview CraftMyPDF Sample" }).click();
  const preview = page.getByRole("dialog", { name: "A4 Invoice Preview · Sample" });
  const frame = preview.getByTitle("CraftMyPDF sample invoice PDF");
  await expect(frame).toHaveAttribute("src", /^blob:/);
  const print = preview.getByRole("link", { name: "Open sample PDF for printing" });
  expect((await frame.getAttribute("src"))?.split("#")[0]).toBe(await print.getAttribute("href"));
  await preview.getByRole("button", { name: "Close", exact: true }).click();
  await expect(preview).toHaveCount(0);
  expect(requests).toBe(1);
});

test("independent template lifecycle, cashier reprint and backup restore", async ({ page, browser }, info) => {
  test.skip(!fixture || process.env.TEMPLATE_RESTART === "1" || !invoice, "Requires an isolated template fixture.");
  test.setTimeout(120000);
  const headers = await login(page, "staging-owner");
  const baseline = await page.request.get(`/api/v2/invoices/${invoice}`, { headers });
  expect(baseline.ok()).toBe(true);
  const exact = await baseline.json();
  await openTemplates(page);
  for (const kind of formats) {
    const card = page.getByRole("region", { name: title[kind] });
    const response = await page.request.get(`/api/templates/manage/${kind}/starter`, { headers });
    expect(response.ok()).toBe(true);
    const { source } = await response.json();
    const marker = `ACCEPTANCE ${kind.toUpperCase()}`;
    const upload = card.locator("input[type=file]");
    await expect(card.getByRole("button", { name: "Upload Custom" })).toBeVisible();
    if (kind === "a4") {
      for (const malformed of [source + "{% if %}", source + "{% include 'other.html' %}", source + "<script></script>",
        source.replace("shopmanager: a4", "shopmanager: thermal"), source.replace("{{ invoice.total }}", ""),
        source + "{{ invoice.total | safe }}", source + "<style>body{display:none}</style>", source + "<section>"]) {
        const rejected = await page.request.post("/api/templates/manage/a4/upload?filename=invalid.html", {
          headers: { ...headers, "Content-Type": "application/octet-stream" }, data: Buffer.from(malformed),
        });
        expect(rejected.status(), await rejected.text()).toBe(422);
      }
      await expect(card.getByText("Default layout", { exact: true })).toBeVisible();
    }
    const picker = page.waitForEvent("filechooser");
    await card.getByRole("button", { name: "Upload Custom" }).click();
    await (await picker).setFiles({ name: `acceptance-${kind}.html`, mimeType: "text/html",
      buffer: Buffer.from(source.replace("<header>", `<header><p>${marker}</p>`)) });
    await expect(card.getByText(/was validated and saved as a draft/)).toBeVisible();
    expect(await upload.count()).toBe(1);
    await card.getByRole("button", { name: "Preview version" }).click();
    const modal = page.getByRole("dialog");
    const document = modal.frameLocator("iframe");
    await expect(document.getByText(marker)).toBeVisible();
    await expect(document.getByText("CGST", { exact: false }).first()).toBeVisible();
    await expect(document.getByText("Premium stainless-steel", { exact: false })).toBeVisible();
    await modal.getByLabel("GST sample").selectOption("true");
    await expect(document.getByText("IGST", { exact: false }).first()).toBeVisible();
    await modal.screenshot({ path: info.outputPath(`${kind}-preview.png`) });
    await modal.getByRole("button", { name: "Confirm test" }).click();
    await card.getByRole("button", { name: "Activate version" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Confirm", exact: true }).click();
    await expect(card.getByText("Custom active")).toBeVisible();
    const printed = await page.request.get(`/api/invoices/${invoice}/html?template_type=${kind}`, { headers });
    const rendered = await printed.text();
    expect(rendered).toContain(marker);
    expect(rendered).toContain(exact.total);
    await writeFile(info.outputPath(`saved-${kind}.html`), rendered, "utf8");
  }

  const cashier = await browser.newPage({ baseURL: process.env.STARTUP_BASE_URL });
  const cashierHeaders = await login(cashier, "staging-cashier");
  const denied = await cashier.request.post("/api/templates/manage/a4/upload?filename=denied.html", {
    headers: { ...cashierHeaders, "Content-Type": "application/octet-stream" }, data: Buffer.from("denied"),
  });
  expect(denied.status()).toBe(403);
  for (const operation of ["restore", "activate", "delete", "previewed"]) {
    const modification = await cashier.request.post(`/api/templates/manage/a4/${operation}`, {
      headers: cashierHeaders, data: { revision: null, version_id: null },
    });
    expect(modification.status()).toBe(403);
  }
  await cashier.goto("/history");
  await cashier.getByRole("row").filter({ hasText: exact.invoice_no }).getByTitle("View Invoice").click();
  for (const [name, kind] of [["Print A4", "a4"], ["Print Thermal", "thermal"]] as const) {
    const response = cashier.waitForResponse(reply => reply.url().includes(`/html?template_type=${kind}`));
    await cashier.getByRole("button", { name, exact: true }).click();
    expect(await (await response).text()).toContain(`ACCEPTANCE ${kind.toUpperCase()}`);
  }
  await cashier.close();

  for (const kind of formats) {
    const card = page.getByRole("region", { name: title[kind] });
    await card.getByRole("button", { name: "Restore Default" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Confirm", exact: true }).click();
    await expect(card.getByText("Default layout", { exact: true })).toBeVisible();
    const own = await page.request.get(`/api/invoices/${invoice}/html?template_type=${kind}`, { headers });
    expect(await own.text()).not.toContain(`ACCEPTANCE ${kind.toUpperCase()}`);
    const other = kind === "a4" ? "thermal" : "a4";
    const untouched = await page.request.get(`/api/invoices/${invoice}/html?template_type=${other}`, { headers });
    expect(await untouched.text()).toContain(`ACCEPTANCE ${other.toUpperCase()}`);
    await card.getByRole("button", { name: "Restore version" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Confirm", exact: true }).click();
    await expect(card.getByText("Custom active")).toBeVisible();
  }
  const backup = await page.request.get("/api/backup/export", { headers });
  expect(backup.ok()).toBe(true);
  const restored = await page.request.post("/api/backup/import", { headers,
    multipart: { file: { name: "fixture.json", mimeType: "application/json", buffer: await backup.body() } } });
  expect(restored.ok(), await restored.text()).toBe(true);
  const after = await page.request.get(`/api/v2/invoices/${invoice}`, { headers });
  expect((await after.json()).calculation).toEqual(exact.calculation);
  expect((await after.json()).total).toEqual(exact.total);
  await page.setViewportSize({ width: 430, height: 900 });
  await expect(page.getByLabel("Settings section")).toHaveValue("templates");
  const thermalCard = page.getByRole("region", { name: title.thermal });
  await expect.poll(() => thermalCard.evaluate(card => card.scrollWidth <= card.clientWidth + 1)).toBe(true);
  await thermalCard.screenshot({ path: info.outputPath("template-mobile.png") });
});

test("active versions and saved totals survive backend restart", async ({ page }) => {
  test.skip(!fixture || process.env.TEMPLATE_RESTART !== "1" || !invoice, "Requires the restarted isolated run.");
  const headers = await login(page, "staging-cashier");
  for (const kind of formats) {
    const rendered = await page.request.get(`/api/invoices/${invoice}/html?template_type=${kind}`, { headers });
    expect(rendered.ok()).toBe(true);
    expect(await rendered.text()).toContain(`ACCEPTANCE ${kind.toUpperCase()}`);
  }
});
