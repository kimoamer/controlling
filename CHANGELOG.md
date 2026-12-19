# Changelog

Versions follow [Semantic Versioning](https://semver.org). See [docs/integration.md](docs/integration.md) for what each number means here.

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
