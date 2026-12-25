"""
ShopManager OS — Default Jinja2 Templates
"""

THERMAL_DEFAULT_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>Receipt</title>
    <style>
        @media print { .invoice-box { border: 0; box-shadow: none; padding: 0; } thead { display: table-header-group; } tr { break-inside: avoid; } }
        body { font-family: monospace; font-size: 12px; margin: 0; padding: 10px; width: 80mm; }
        .center { text-align: center; }
        .header h2 { margin: 0 0 5px 0; font-size: 16px; }
        .divider { border-top: 1px dashed #000; margin: 10px 0; }
        table { width: 100%; border-collapse: collapse; }
        table th, table td { padding: 3px 0; text-align: right; }
        table th:first-child, table td:first-child { text-align: left; }
        .totals { margin-top: 10px; }
        .totals p { margin: 3px 0; display: flex; justify-content: space-between; }
        .grand-total { font-size: 14px; font-weight: bold; border-top: 1px dashed #000; padding-top: 5px; margin-top: 5px; }
    </style>
</head>
<body>
    <div class="header center">
        <h2>{{ settings.shop.businessName | default('Shop Name') }}</h2>
        <div>{{ settings.shop.address | default('') }}</div>
        <div>GSTIN: {{ settings.gst.gstin | default('') }}</div>
        <div>Ph: {{ settings.shop.phone | default('') }}</div>
    </div>
    
    <div class="divider"></div>
    
    <div>
        Inv: {{ invoice.invoice_no }}<br>
        Date: {{ invoice.invoice_date }}<br>
        To: {{ invoice.customer_name }}
    </div>
    
    <div class="divider"></div>
    
    <table>
        <thead>
            <tr>
                <th>Item</th>
                <th>Qty</th>
                <th>Amt</th>
            </tr>
        </thead>
        <tbody>
            {% for item in invoice.items %}
            <tr>
                <td>{{ item.description }}</td>
                <td>{{ item.qty }}</td>
                <td>{{ "%.2f"|format(item.qty * item.rate) }}</td>
            </tr>
            {% endfor %}
        </tbody>
    </table>
    
    <div class="divider"></div>
    
    <div class="totals">
        <p><span>Subtotal:</span> <span>{{ "%.2f"|format(invoice.subtotal) }}</span></p>
        <p><span>CGST:</span> <span>{{ "%.2f"|format(invoice.cgst) }}</span></p>
        <p><span>SGST:</span> <span>{{ "%.2f"|format(invoice.sgst) }}</span></p>
        {% if invoice.igst %}<p><span>IGST:</span><span>{{ "%.2f"|format(invoice.igst) }}</span></p>{% endif %}
        <p class="grand-total"><span>Total:</span> <span>₹{{ "%.2f"|format(invoice.total) }}</span></p>
    </div>
    
    <div class="divider"></div>
    <div class="center">
        Thank You! Visit Again.
    </div>
</body>
</html>
"""
