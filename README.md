# Controlling

Cost center coverage, allocation and management accounting on top of the ERPNext ledger.

Version 0.1.0 measures the ledger and changes nothing: open **Cost Center and Statement Coverage**, choose a
company and a period, and it shows how much is on a real cost center, mapped to a statement line and proven by
document rows, with every exception and its voucher.

- [How the report, fields and documents fit together](docs/integration.md)
- [Changelog](CHANGELOG.md)

```bash
bench --site <site> install-app controlling
bench --site <site> run-tests --app controlling
bench --site <site> execute controlling.tests.demo.create
```
