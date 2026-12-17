# Payment Policy

Harbor & Co. Demo Store. This is a fictional policy for the demo company. It is not a real merchant policy.

## Accepted payments

Harbor & Co. accepts credit cards, debit cards, and the store's saved payment method. The charge is created against the order total, including tax and shipping. One successful payment settles one order. A second successful payment for that same order is not a new purchase. It is handled by the duplicate payment procedure.

## Payment statuses

- Pending: the charge has been submitted and the order must not ship.
- Succeeded: the charge was captured. The order may move from pending to confirmed.
- Failed: the bank or card network declined the charge. The order stays unpaid and must not ship.
- Partially refunded: a succeeded payment has had part of the amount returned.
- Refunded: the full succeeded amount has been returned.

A failed payment is not a refund. Do not create a refund record for a charge that never succeeded. Ask the customer to retry the payment or use another card. The order remains pending until a payment succeeds.

## Payment status questions

When a customer asks whether they were charged, read the payment status and the transaction date on that order. Report pending, succeeded, or failed. Do not guess from the order status alone. An order can be pending because the payment failed or because the payment is still pending.

If the customer says the bank shows a charge but Harbor & Co. shows failed, treat the bank message as a possible authorization hold. Ask for the payment date and amount, then follow the duplicate payment procedure only when Harbor & Co. also has two succeeded payments. A single bank hold with one failed payment is not a duplicate charge.

## Refunds of a payment

A refund of a succeeded payment follows the refund policy for eligibility and the duplicate payment procedure when the customer was charged twice. The credit returns to the original payment method in 5 to 10 business days after approval. Every refund still needs human approval before execution.
