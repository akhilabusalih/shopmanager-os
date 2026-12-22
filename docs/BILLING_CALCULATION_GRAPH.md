# Billing calculation graph

The graph is derived from [BILLING_CALCULATION_FOUNDATION.md](BILLING_CALCULATION_FOUNDATION.md).
It separates the approved staging flow from deferred billing rules and open release gates.

## Checkout authority

```mermaid
flowchart LR
    OWNER["Owner / Settings"] --> PAIR["Active pricing and calculation pair"]
    PAIR --> PROFILE["Named profile"]
    PAIR --> CALC["Approved calculator revision"]

    BILL["Billing screen"] --> QUOTE["POST invoice quote"]
    QUOTE --> RESOLVE["Price resolver"]
    PROFILE --> RESOLVE
    CALC --> RESOLVE

    RESOLVE --> CATALOG{"Catalog or profile match?"}
    CATALOG -->|"Profile entry"| P["Profile rate"]
    CATALOG -->|"No entry"| FB["Visible catalog fallback"]
    CATALOG -->|"Manual override"| OV["Authorized override"]

    P --> LINE["Resolved line"]
    FB --> LINE
    OV --> LINE
    LINE --> CALCULATE["Invoice calculator"]
    CALCULATE --> TAX["Taxable amount and GST components"]
    TAX --> QUOTED["Signed quote with breakdown"]

    QUOTED --> GRID["Line grid"]
    QUOTED --> SUMMARY["Billing summary"]
    QUOTED --> PREVIEW["A4 and thermal preview"]
    GRID --> SAVE["Confirmed Save"]
    SUMMARY --> SAVE
    PREVIEW --> SAVE

    SAVE --> VERIFY["Re-resolve and verify signed quote"]
    VERIFY --> IDEM["Durable submission and idempotency key"]
    IDEM --> TX["MongoDB transaction"]
    TX --> INVOICE["Invoice and calculation snapshot"]
    TX --> STOCK["Stock and inventory effects"]
    INVOICE --> HISTORY["History"]
    INVOICE --> PRINT["Template render and reprint"]
    INVOICE --> REPORT["Reports and CSV"]
```

## Owner configuration and release workflow

```mermaid
flowchart TD
    ACTIVE["Active revision pair"] --> DUP["Duplicate active configuration"]
    DUP --> PROFILE_EDIT["Edit named profile rates"]
    DUP --> STAGE_EDIT["Edit pre-tax line-discount stage"]

    PROFILE_EDIT --> SANDBOX["Test bill sandbox"]
    STAGE_EDIT --> SANDBOX
    SANDBOX --> REVIEW["Review examples and exact differences"]
    REVIEW --> APPROVE["Owner approval with revision digest"]
    APPROVE --> ACTIVATE["Separate server-authorized activation"]
    ACTIVATE -->|"Success"| LIVE["Future bills use new active pair"]
    ACTIVATE -->|"Conflict or failure"| RETAIN["Keep current pair active"]

    LIVE --> TILL["Select profile at till"]
    TILL --> QUOTE["Authoritative quote"]
    QUOTE --> SALE["Issue and print sale"]
    SALE --> HISTORY["Preserve original invoice snapshot"]
```

## Scope boundary

```mermaid
flowchart LR
    subgraph APPROVED["Approved in isolated staging"]
        A1["Saved-result compatibility"]
        A2["Verified place of supply"]
        A3["Named pricing profiles"]
        A4["Visible catalog fallback"]
        A5["Authorized reasoned overrides"]
        A6["Pre-tax line discount"]
        A7["Original saved amounts on reprint"]
        A8["Status-filter labels in reports"]
    end

    subgraph DEFERRED["Deferred until separately approved"]
        D1["Binding inclusive-price reconciliation"]
        D2["Direct permanent IGST policy"]
        D3["Cash round-off"]
        D4["Invoice-wide discount allocation"]
        D5["Partial returns and credit notes"]
        D6["Supplier and batch pricing"]
        D7["Cost markup and target margin"]
        D8["Quantity tiers and automatic eligibility"]
    end

    subgraph GATES["Open release gates"]
        G1["Legacy and custom-template validation"]
        G2["Four-core sustained workload"]
        G3["LAN and browser paint measurements"]
        G4["Full 15-minute and 60-minute runs"]
        G5["Unresolved-attempt restore reconciliation"]
        G6["Production cutover approval"]
    end

    APPROVED --> GATES
    DEFERRED -. separate scope and sign-off .-> GATES
```
