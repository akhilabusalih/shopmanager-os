"""Downloadable custom layouts using the public template contract."""

_BODY = """
<style>
body { font: 12px Arial, sans-serif; color: #142335; padding: 12px; }
header { border-bottom: 2px solid #142335; margin-bottom: 12px; }
h1 { margin: 0 0 4px; font-size: 1.55em; }
p { margin: 4px 0; }
table { width: 100%; border-collapse: collapse; margin: 12px 0; table-layout: fixed; }
th, td { text-align: left; padding: 4px 2px; border-bottom: 1px solid #bec8d2; vertical-align: top; }
th:first-child { width: 42%; }
th:last-child, td:last-child { text-align: right; }
tr { break-inside: avoid; }
.totals { text-align: right; }
.terms { white-space: pre-line; }
</style>
<header>
  {% if shop.logo %}<img src="{{ shop.logo }}" width="88" alt="Shop logo">{% endif %}
  <h1>{{ shop.name }}</h1>
  <p>{{ shop.address }} {{ shop.city }} {{ shop.pin_code }}</p>
  <p>{{ shop.phone }} {% if shop.gstin %} · GSTIN {{ shop.gstin }}{% endif %}</p>
</header>
<h2>DOCUMENT_TITLE</h2>
<p><strong>{{ invoice.invoice_no }}</strong> · {{ invoice.invoice_date }}</p>
{% if invoice.transaction_time %}<p>{{ invoice.transaction_time }}</p>{% endif %}
<p>{{ invoice.customer_name }} {{ invoice.customer_address }}</p>
{% if invoice.customer_gstin %}<p>GSTIN {{ invoice.customer_gstin }}</p>{% endif %}
<table>
  <thead><tr><th>Item</th><th>Qty</th><th>Rate</th><th>Total</th></tr></thead>
  <tbody>
  {% for item in invoice.items %}
    <tr>
      <td>{{ item.description }}<br><small>GST {{ item.gst_rate }}% · Disc. {{ item.discount }} · Taxable {{ item.taxable_amt }}</small></td>
      <td>{{ item.qty }} {{ item.unit }}</td><td>{{ item.rate }}</td><td>{{ item.total_amt }}</td>
    </tr>
  {% endfor %}
  </tbody>
</table>
<section class="totals">
  <p>Discount ₹{{ invoice.discount }}</p>
  <p>Taxable subtotal ₹{{ invoice.subtotal }}</p>
  {% for tax in invoice.tax_lines %}<p>{{ tax.label }} ₹{{ tax.amount }}</p>{% endfor %}
  <h2>Payable ₹{{ invoice.total }}</h2>
  <p>{{ invoice.amount_in_words }}</p>
  <p>{{ invoice.payment_method }} · {{ invoice.status }}</p>
</section>
<footer><p class="terms">{{ shop.terms }}</p><p>{{ shop.footer }}</p></footer>
"""


def starter_template(kind: str) -> str:
    title = "GST Invoice" if kind == "a4" else "Thermal Receipt"
    return f"{{# shopmanager: {kind} #}}\n" + _BODY.replace("DOCUMENT_TITLE", title)
