# Custom invoice templates

Paths under `test-results/` identify local verification artifacts. Those files are generated outside the tracked source tree.

Open **Settings → Invoice Templates**. Each local print format has its own layout, drafts and activation history. An administrator can download a starter file, upload an edited UTF-8 file, preview both GST samples, print a sample, confirm the test, and activate the version. A cashier can preview the active layout and print saved invoices.

## CraftMyPDF A4

The [local A4 layout sample](invoice-alignment-sample.pdf) illustrates the aligned item columns and split footer using sample details. This PDF is a design reference. Live local rendering is pending integration.

The supplied `5cc77b231c1878f8.template` is a native CraftMyPDF export. Use the corresponding design from **Manage Templates** and its ID. If re-importing the exact export creates a new ID, configure that ID. Set `CRAFTMYPDF_API_KEY` in the backend credential configuration. Use **Preview CraftMyPDF Sample** to check the layout and scan its sample barcode before enabling live output. Set `CRAFTMYPDF_LIVE_A4=true` after approving external processing and restart the backend.

Settings Preview sends synthetic data. Print Draft, checkout printing and Invoice History use the same provider template with the required invoice fields. Draft PDFs carry a **DRAFT – NOT A TAX INVOICE** mark on every page. Save Draft continues to save the draft locally. The browser displays the actual PDF with its print controls. Provider or configuration errors are shown to the operator, and the installed A4 export needs an IGST field to support interstate GST invoices. Thermal receipts use their local layout.

## File contract

Use a UTF-8 HTML or Jinja file of at most 64 KB. Accepted extensions are `.html`, `.htm`, `.j2`, `.jinja` and `.jinja2`. Begin with `{# shopmanager: a4 #}` or `{# shopmanager: thermal #}`. The application supplies the A4 page dimensions or the selected thermal paper width, including the existing 80 mm and 58 mm settings. Select matching paper in the browser print dialog and printer driver.

The downloadable starter files show the required output and use this public context.

| Context | Fields |
| --- | --- |
| `shop` | `name`, `address`, `city`, `state`, `pin_code`, `phone`, `email`, `gstin`, `logo`, `terms`, `footer`, `bank_name`, `account_number`, `ifsc`, `upi_id` |
| `invoice` | `invoice_no`, `invoice_date`, `transaction_time`, `customer_name`, `customer_phone`, `customer_address`, `customer_gstin`, `customer_state`, `payment_method`, `status`, `subtotal`, `discount`, `cgst`, `sgst`, `igst`, `total`, `amount_in_words` |
| `item` in `{% for item in invoice.items %}` | `description`, `hsn`, `qty`, `unit`, `rate`, `basis`, `discount`, `gst_rate`, `taxable_amt`, `cgst_amt`, `sgst_amt`, `igst_amt`, `total_amt` |
| `tax` in `{% for tax in invoice.tax_lines %}` | `label`, `amount` for each applicable saved component |
| `paper` | `width`, `kind` |

Print the shop name, invoice number and date, taxable subtotal, saved discount, payable total, line descriptions, quantities, rates and totals, and the applicable tax rows. Amount fields are display strings from the saved invoice. A dash means a historical line amount or discount was unavailable. Rates carry their stored display precision and `item.basis` identifies an inclusive or exclusive selling rate. Use the supplied `tax_lines` to render CGST and SGST or IGST.

The restricted templates support simple conditions, the documented item and tax loops, and the filters `default`, `upper`, `lower`, `trim`, `escape` and `e`. The renderer rejects unsupported field access, calls, arithmetic, imports, nested loops, active HTML and external resources. Use static HTML and inline or local style blocks without CSS imports or page-size directives. Logo and image sources accept embedded PNG, JPEG, GIF or WebP. The renderer escapes invoice text and the print frames block scripts. [Jinja sandbox reference](https://jinja.palletsprojects.com/en/stable/sandbox/)

## Lifecycle and recovery

An uploaded version remains a draft after validation. It becomes eligible for activation after the sample test is confirmed. Activation changes only the selected format's active version. The active and previous published versions are retained. **Restore Default** selects the original built-in layout. **Restore version** selects a previous tested version. An administrator can remove an unpublished draft.

The histories live in the existing ShopManager settings backup. Backup import validates managed templates again, retains activation history and assigns fresh edit revisions. The replica-set requirement for whole-store backup restore still applies. Saved invoices are neither rewritten nor recalculated by template changes.

An on-screen or browser-generated print verifies the document layout and saved fields. For a physical thermal printer, print the 80 mm or 58 mm sample from the same till before activation and check the selected roll size, scale and margins.

## Verification in the isolated ShopManager installation

The browser suite uploaded and activated both custom formats, rejected unsuitable templates and cashier changes, and checked that Invoice History requested the active layout for each format. Default restoration and rollback were exercised independently. The backup round trip preserved the exact invoice calculation and payable amount. Both custom formats still rendered after restart. [Browser scenario](../tests/browser/invoice-templates.spec.ts) · A4 saved invoice (local artifact `test-results/invoice-template-evidence/saved-a4.html`) · Thermal saved receipt (local artifact `test-results/invoice-template-evidence/saved-thermal.html`)
