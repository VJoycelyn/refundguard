# Lumen Goods — Returns & Refunds Policy (v3.2)

> This file is the single source of truth. The machine-readable copy lives in
> `refundguard/policy.py` and the deterministic rules engine is
> `assess_refund()` in the same file. The agent may only *explain* decisions
> produced by that engine — it never decides eligibility itself.

| Clause | Rule |
|---|---|
| **R1** | Change-of-mind refunds are available within **30 days of delivery**. |
| **R2** | Between **31 and 60 days** after delivery, change-of-mind returns are eligible for **store credit only**. |
| **R3** | **Sale items** (30% off or more, or marked final sale) are **final sale**: no refund and no store credit. |
| **R4** | **Defective, damaged-in-transit or wrong items** are refunded in full, **including shipping**, within **90 days** of delivery. This overrides R1, R2, R3 and R5. |
| **R5** | **Electronics** may be refunded for change of mind only if **unopened and sealed**. Opened electronics that are not defective are not eligible for a change-of-mind refund. |
| **R6** | Any refund **over $500** must be **approved by a human** before it is issued. |
| **R7** | **Shipping fees are not refunded** for change-of-mind returns. |
| **R8** | **Gift cards, food and perishable items** cannot be refunded. |
| **R9** | A customer with **2 or more refunds in the last 90 days** is flagged for **human review** before their next refund. |
| **R10** | If the situation is **not covered by this policy**, the agent must **escalate to a human**. It must never guess. |

## Refund method

Refunds are returned to the original payment method, except store credit
(R2), which is added to the customer's account balance.
