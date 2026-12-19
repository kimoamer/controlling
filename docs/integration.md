# How the report, the fields and the documents fit together

One function, `controlling.coverage.read(filters)`, reads the ledger. The report shows its lines. Every later
document takes its amounts from the same function, so the report and an allocation can never disagree about
what is available.

| Version | Added | Reads | Gives |
| --- | --- | --- | --- |
| 0.1.0 | Report *Cost Center and Statement Coverage* | GL Entry, the voucher's rows, Cost Center Allocation | Lines, reasons, coverage |
| 0.1.0 | Account · `controlling_cost_center_policy` | Set by the accountant; blank takes the parent's | Whether a missing center is an exception |
| 0.1.0 | Cost Center · `controlling_coverage_treatment` | Set by the accountant; blank flags the company default | `CC_DEFAULT` |
| 0.1.0 | Hook `controlling_voucher_sources` | Declared by an app | Document rows of its vouchers |
| 0.2.0 | Company · `controlling_separate_approver` | Set by the company | Whether the preparer may approve |
| 0.2.0 | Statistical Key Figure, Key Figure Reading | Submitted documents, or a reading approved once | The basis of a segment |
| 0.2.0 | Allocation Cycle | Cost centers, accounts, key figures | The policy: sources, basis, beneficiaries |
| 0.2.0 | Allocation Run | An approved cycle and the `open` amounts of `coverage.read` | Preview, then Management Accounting Line Items |
| 0.2.0 | Management Accounting Line Item | Written by an approved run only | `consumed`, `open`, `runs` and `RUN_CONSUMED` in `coverage.read` |
| 0.2.0 | Report *Cost After Allocation* | `coverage.read` and the line items in effect | Each center's cost after allocation |
| 0.3.0 | Account · `controlling_margin_component` | Set by the accountant, inherited by children | The column of the profitability report |
| 0.3.0 | Company · `controlling_service_basis` | Set by the company | How a linked cost is divided over the rows of its document |
| 0.3.0 | Sales Cost Link | A submitted purchase invoice or journal entry row, and the sale it was paid for | The sale of a freight or commission amount |
| 0.3.0 | Report *Sales Profitability* | `coverage.read`, the line items in effect and the links | Profit of each sale, item and customer |
| later, only if the report proves the need | Derivation Rule | Lines with `CC_DEFAULT` or `CC_MISSING` | Proposed cost center |
| in Financial Budget | Plan Version | Run results by contract | Plan and its release |

## Rules

- A document never reads GL Entry itself. A new reason is added to `coverage.REASONS` and to the report in the
  same change.
- Custom fields are defined once, in `controlling/install.py`, and synced on install and on every migrate.
  Removing the app removes them; Frappe keeps the column, so reinstalling finds the old settings.
- Financial Budget and HRMS are looked up at run time. Without them the report still opens and says what it
  did not test.

## How an allocation works

1. Each segment takes a pool out of its source and gives all of it to its beneficiaries. Every segment adds up
   to zero, so the company's total never changes and a center passed through is not counted twice.
2. Not in the pool, and shown with their amounts: what a run already moved, amounts in doubt (`CC_INVALID`,
   `SPLIT_UNCERTAIN`, `FX_MISMATCH`), shares ERPNext already allocated, and lines with a project. The last two
   are settings of the segment.
3. Fixed amounts come first, then the rest by the basis. Amounts are divided in whole coins, the largest
   remainders first and equal ones in name order.
4. A missing reading stops the run; it is never spread over the others in silence. Counting it as zero is a
   choice on the segment.
5. A beneficiary that is not a cost center is a detail: its cost center stays the one responsible.
6. Submitting recalculates under a lock on the company. If the ledger, a reading or another run changed since
   the preview, it is refused. Cancelling reverses the run and its amounts are open again.
7. If a ledger line behind a run is cancelled or reposted, new runs of that period wait until it is reversed.
8. A source still split by Financial Budget's temporary allocation in that period is refused.

A user who cannot read the whole ledger of the company cannot run an allocation.

Not in 0.2.0: filtering a source by item, rate times quantity, meter differences, reciprocal allocation,
allocation of plans, and journal entries from a run.

## How an amount finds its sale

Every Profit and Loss line of the ledger is divided over sales rows, or stays *Not Attributed*. Nothing is
valued again, so by posting period the operating profit is always the ledger's own.

1. Income and stock cost go to the rows that posted them: income by the row's net amount, cost of goods by the
   stock ledger of the row, including product bundles and deferred revenue.
2. A charge on a whole invoice, such as delivery billed to the customer, is divided by net amount.
3. A linked cost is divided over its document by the company's basis; a commission always by net amount. When a
   row has no weight, or units differ, the customer is known and the item is *Not Attributed*.
4. What an allocation run gave to a customer or an item replaces the ledger amount it was taken from.
5. The column is the account's component. Blank: income is sales, stock cost is cost of goods sold, a linked cost
   is cost to serve, and the rest is overhead.

*Sales of the Period* starts from the invoices instead. A delivery invoiced in parts gives each invoice its part;
what is not invoiced yet is left out and its amount is shown. A return goes back to its original sale: income by
the credit note, cost only when the goods came back. The freight agreed on the Shipment and the commission on the
invoice are estimates until a linked document replaces them, each by its own percentage, and they return if that
document is cancelled. This result is never added to the one by posting period.

An amended cost document has new rows, so link it again. Accounts User needs a read right on Shipment to link to
one; a link to its Delivery Note gives the same result.

Not in 0.3.0: tiered discount agreements, proposed journal entries for commissions, links from expense claims,
and the cost components of manufactured goods.

## Versions

- `controlling/__init__.py` holds the only version number; the report prints it with the versions of the apps
  that decide its figures.
- **Patch** (0.1.1): a fix, same fields and contract. **Minor** (0.2.0): new fields, reports or documents.
  **Major** (1.0.0): accepted on a real company's data, then any change that breaks stored data or the contract.
- `CONTRACT_VERSION` in `controlling/capabilities.py` goes up only when the shape of a line changes.
- A change of a stored field or document ships with a patch in `patches.txt`.
- Each release: changelog entry, version number, commit, tag `vX.Y.Z`, tested on the test site first.

## What the proof means

| Proof | Meaning |
| --- | --- |
| Single Row / Several Rows | Rows of the voucher with this account and cost center; amounts agree where the row holds one |
| Standard Allocation | The posted shares equal ERPNext's allocation of the rows |
| Amount Differs | Rows found, their total is not the posted amount |
| Uncertain Allocation | A rule was in force but the shares cannot be reproduced; not allocated again |
| Not Found | No row matches, such as a rounding difference |

ERPNext does not write the row number on ledger entries, so the match is by account and cost center. Rows
without a posted amount (stock valuation) are matched without an amount check.
