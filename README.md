# Controlling

Cost center coverage, allocation and management accounting on top of the ERPNext ledger.

Nothing here posts to the ledger, except a **Production Cost Settlement** that someone approved in a company whose policy
opens it. Open the **Controlling** workspace:

1. **Cost Center and Statement Coverage** shows how much is on a real cost center, mapped to a statement line
   and proven by document rows, with every exception and its voucher.
2. **Allocation Cycle** holds the policy: what to take, by which basis, to whom. Someone else approves it.
3. **Allocation Run** previews a cycle for a period. Submitting puts it in effect, cancelling reverses it.
4. **Cost After Allocation** shows each cost center before and after, down to products or customers.
5. **Sales Profitability** follows each sale from its price to the profit left after its goods, freight,
   commission and allocated costs. **Sales Cost Link** ties a late freight or commission bill to its sale.
6. **Production Cost** explains production orders: what they cost, what is in process, why they differ from the
   standard, and how much capacity each department left unused. **Activity Price** holds the approved hourly price.

7. **Monthly Cost Allocation** is one sheet for a month: the expenses of the ledger, the shares a file proves, the
   documents made from them and a reconciliation. **Loading Evidence** proves a cost put on goods by hand.
8. **Advanced Profitability Statement** compares the plan released by Financial Budget with the actual result, before
   and after allocation, by cost center, item, customer or **Sales Channel**.

9. **Production Cost Settlement** settles a month of production: the difference between the actual cost of the goods and
   what was loaded on them goes to what was sold and to what is left, through a standard Stock Reconciliation. Closed
   until a **Production Settlement Policy** opens it. **Settled Production Cost** shows each sale before and after.

The same code serves any activity; `controlling/tests/demo.py` builds a university and a factory from settings, and
`controlling/tests/factory.py` a factory of five months with an independent calculation to check every report against.

- [How the report, fields and documents fit together](docs/integration.md)
- [دليل التشغيل بالعربية](README_AR.md)
- [Changelog](CHANGELOG.md)

```bash
bench --site <site> install-app controlling
bench --site <site> run-tests --app controlling
bench --site <site> execute controlling.tests.demo.create
```
