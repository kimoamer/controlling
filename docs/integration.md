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
| 0.2.0 planned | Allocation Cycle | Amounts still open in `coverage.read` | The policy: sources, driver, targets |
| 0.2.0 planned | Allocation Run | An approved cycle and one reading of the ledger | Result lines; the report adds `RUN_CONSUMED` and `DRIVER_MISSING` |
| later, only if the report proves the need | Derivation Rule | Lines with `CC_DEFAULT` or `CC_MISSING` | Proposed cost center |
| in Financial Budget | Plan Version | Run results by contract | Plan and its release |

## Rules

- A document never reads GL Entry itself. A new reason is added to `coverage.REASONS` and to the report in the
  same change.
- Custom fields are defined once, in `controlling/install.py`, and synced on install and on every migrate.
  Removing the app removes them; Frappe keeps the column, so reinstalling finds the old settings.
- Financial Budget and HRMS are looked up at run time. Without them the report still opens and says what it
  did not test.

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
