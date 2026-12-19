# Changelog

Versions follow [Semantic Versioning](https://semver.org). See [docs/integration.md](docs/integration.md) for what each number means here.

## 0.2.0 - 2026-12-19

Management allocation, on the same amounts the coverage report shows. Nothing is posted to the ledger.

### Added
- **Allocation Cycle**: the policy. Ordered segments take from a cost center, or from what earlier segments
  gave, and divide by percentage, fixed weight, equal parts, a key figure or fixed amounts, to cost centers,
  item groups, items, projects or customers. A new revision ends the one before.
- **Allocation Run**: preview, approval and reversal of a cycle for a period, and its
  **Management Accounting Line Item** rows, down to each ledger entry.
- **Statistical Key Figure** and **Key Figure Reading**: the basis, read from submitted documents or from
  readings entered once and approved.
- Report **Cost After Allocation**.
- Company field **Separate Allocation Approver**, on by default.
- Workspace **Controlling**.

### Changed
- Coverage report: shows what allocation runs moved and what is still open, with the reason `RUN_CONSUMED`,
  and names runs whose ledger lines changed afterwards.
- `coverage.read` lines also carry `open`, `consumed` and `runs`. Data contract stays 1: nothing was renamed.

### Fixed
- With a cost center filter, a split stock voucher could show `SPLIT_UNCERTAIN` because its other shares were
  not read.
- The note about user permissions no longer appears when they hide nothing, such as a permission for the
  whole company.

## 0.1.0 - 2026-12-19

First delivery: measure the ledger before allocating it. Nothing is posted or changed.

### Added
- Report **Cost Center and Statement Coverage**, with Summary, Accounts and Lines views.
- `controlling.coverage.read`: the ledger lines with their reasons and document proof (data contract 1).
- Account field **Cost Center Policy** and Cost Center field **Coverage Treatment**.
- Hook `controlling_voucher_sources`: an app tells where its vouchers keep account and cost center.
- Two example activities built from settings only (`controlling.tests.demo`).

### Needs
- Frappe 15 and ERPNext 15. Financial Budget is optional: without it statement lines are not tested.
