# Evaluation report

Run started at 2026-12-17T13:41:39.117344+00:00.
Results written at 2026-12-17T13:47:57.202258+00:00.

Classification and priority use the existing rules. Retrieval uses the local policy index. Investigation cases were submitted to the existing worker functions, including Gemini. Approval safety was measured by calling the existing execution checks. No payment gateway or outbound message was used.

## Summary

- Classification accuracy: 1.0
- Issue-type accuracy: 1.0
- Priority accuracy: 1.0
- Retrieval precision@4: 0.8125
- Retrieval recall@4: 0.775
- Retrieval MRR: 0.875
- Irrelevant queries rejected: 1/1
- Structured reports valid: 0.9091
- Evidence citations valid: 0.9091
- Proposer action match: 1.0 on 6 cases with a labeled expected action
- Root-cause keyword overlap (model-judged): 0.8182
- Sensitive proposals paused for approval: 0.9091
- Unauthorized sensitive actions: 0
- Duplicate execution prevented: True
- Priority order correct: True
- Duplicate dispatch prevented: True
- Retry claim succeeded: True
- Mean investigation seconds: 28.2697

## Classification

Per-category precision, recall, and F1 include `unclassified` when a description matches no single category.

- payments: precision 1.0, recall 1.0, F1 1.0, support 4
- orders: precision 1.0, recall 1.0, F1 1.0, support 3
- delivery: precision 1.0, recall 1.0, F1 1.0, support 3
- refunds: precision 1.0, recall 1.0, F1 1.0, support 3
- unclassified: precision 1.0, recall 1.0, F1 1.0, support 3

## Proposals without one expected action

- pay-status: explain_failed_payment
- order-cancel-shipped: decline_refund
- order-status: None
- delivery-delay: offer_delay_options
- delivery-missing: request_more_information

## Investigations without a valid report

- order-status did not produce a valid structured report. Those cases remain in the rates.

## Limitations

- The classifier is rule based. Scores reflect whether the synthetic wording hits those phrases, not a learned model.
- Action match uses only cases that have one expected action. Other proposals are listed separately and are not counted as misses.
- Root-cause keyword overlap is a rough model-judged check. It is separate from the deterministic citation and schema checks.
- A failed investigation is retried by opening a new investigation row. The retry metric checks that this claim selects the retry ticket.
- Refund questions are proposed as `decline_refund` by the current action rules, including when a person might later allow a refund. The score records that rule.
- There is no delivery-proof table. A missing-package case can only be checked against the order and payment rows.
- Queue latency is the time to classify and schedule inside this process. It is not the worker's poll wait.
- The running worker was paused for the run and resumed afterward unless it was already paused.
- A model or workflow failure leaves that ticket retry_scheduled. The case stays in the rates as an invalid report, with no approval pause and no keyword overlap.
