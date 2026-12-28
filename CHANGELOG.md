# Changelog

Versions follow [Semantic Versioning](https://semver.org). See [docs/integration.md](docs/integration.md) for what each number means here.

## 0.14.3 - 2026-12-28

### Fixed
- An amount entered or imported for a cost of which nothing belongs to goods, because nothing was spent or all of it is of
  the period, was kept in *Weights and Amounts* and counted for nothing: a settlement could be approved with 400 in its
  table that no receipt had. A file of it is refused and the table stays, and a draft with it cannot be sent for review
  (`BASIS_TOTAL`). An amount of zero, or none, is right. Weights are not held to a sum.
- While a loaded cost had no entry in the ledger (`MISSING_ACTUAL`), a file that left out a receipt carrying that cost, or
  whose weights came to nothing, replaced a good table. It is refused with the names of the receipts. A good file is
  taken, and the settlement stays blocked until the entry is there. What amounts have to come to is asked then.
- The same for a cost the policy does not let onto goods that carry none of it (`NOTHING_LOADED`).
- With amounts, every file was refused while the cost of the month was a credit or its period cost was more than all of it:
  no amounts could come to that. What is wrong is still said on the page, and the file is no longer refused for it.
- The same when the receipt left out is of goods the policy keeps the cost from: no file can name it. The settlement is
  blocked by it, and the file is taken.
- Amounts with more decimals than the currency were refused as "come to 400.0, and 400.0 belongs to goods". The message says
  what is wrong with them.

No document is posted differently, no figure of a settlement changes, and nothing has to be migrated. A settlement that was
approved with such an amount stays as it is; `docs/tools/settlements_to_check.py` lists it as `ROW_NOT_USED`.

## 0.14.2 - 2026-12-28

### Fixed
- *Settled Production Cost* added the cost of sales as the stock ledger has it now to the difference that was approved
  before: after a late return, or after a return was cancelled, the sum was a figure nobody had approved. A settlement
  whose books are not those of its approval has no figure there now, in *Goods*, in *Bridge to the Ledger* or in a file of
  either. A line names the settlement, the document and the reason, and no total is given without it. The status is not
  relied on. Entries of a later month, or after the closing time, change nothing. The report writes nothing, and the cost
  stays held.
- *Reverse* of a settlement that was posted in part was stopped by a sale, a transfer or a reservation of goods whose own
  document had been refused. Only the goods that a posted *Stock Reconciliation* gave another value are asked about, and
  the goods on that document have to be those the settlement has for it. The other checks are as they were.
- A file of weights or amounts that could be read but not divide the cost, such as amounts that do not come to it,
  receipts left out or weights of nothing, replaced a good table. It is refused before that. What is in the way for
  another reason, such as the closing time, refuses no file. A month without a policy says so.
- A column with values under a heading nobody knows was left out of a file for a settlement. The file is refused, with the
  heading. Other imports are as before.
- A weight that nine decimals do not keep became another number without a word: 0.0000000014 and 0.0000000006 divided a cost
  in halves. It is refused in a file, on the page and from another program, with whole numbers in the same proportion.
- An import was reported in green while the settlement was still stopped by something else.
- `docs/tools/settlements_to_check.py` listed the settlements of other companies whose names fit the name given as a
  pattern. It takes the whole name, and refuses one that is not there. All companies are read only when none is named.

No document is posted differently, no figure of a settlement changes, and nothing has to be migrated.

## 0.14.1 - 2026-12-28

### Fixed
- *Production Cost Settlement* took a cost that goods carry and that has no entry in the ledger for a cost of nothing, and
  took it off the goods again. It stops now with the company, the month, the account, the center and the amount
  (`MISSING_ACTUAL`). Entries that come to nothing are settled as before.
- A row of *Weights and Amounts* that named no cost or no receipt of the settlement was left out in silence. Every row is
  used once or refused with its number. The template lists only the receipts a cost may belong to, by *Only Goods of*.
- A file of weights with `0,5` was read as 5. Files and rows for a settlement are read strictly: a number has one way to be
  read, a zero is written, and every line has the cells of the first one. A refused file leaves the table as it was. Other
  imports read numbers as before. The table on the page did the same to a weight that was typed or pasted, and took an
  empty cell of a pasted column for 0; both are refused there now, and the row keeps its value.
- The receipts that take nothing of a cost shared by weights or amounts are named under *Notes* and listed with a weight
  of 0, before anybody approves.
- A settlement that has nothing to post was completed before its closing time, in a frozen period, or while ERPNext still
  worked out values. The same is asked now with and without documents, by the worker as well and by *Confirm Review*.
- *Settled Production Cost* showed what a sale had cost before some of it came back. It takes off what the returns of the
  month brought back, up to the closing time.
- *Reverse* compared only the quantity and the value of an item. It compares every batch with the approval, and asks that
  the cancelled documents leave nothing on any account or stock. What differs, or cannot be told, is *Reversal Failed*, and
  the cost stays held.

No figure of a settlement that was right changes, no document is posted differently, and nothing has to be migrated. A
settlement under review or approved with 0.14.0 is worked out again before anything is posted, and stops if one of these
applies to it. Completed ones are not touched: see "Settlements approved with 0.14.0" in
[docs/integration.md](docs/integration.md).

## 0.14.0 - 2026-12-27

### Added
- **Production Cost Settlement**: at the end of a month the cost that belongs to what was made is compared with what stock
  entries already put on it, for every receipt by itself. The difference follows the goods: what was sold keeps its part in
  the expense, and the goods that are left are revalued with a standard *Stock Reconciliation* that moves no quantity. This
  is the first document of this app that posts to the ledger. It is closed in every company until a *Production Settlement
  Policy* is approved there by another person and says which kind of stock it opens. See "How a month of production is
  settled" in [docs/integration.md](docs/integration.md).
- *Production Settlement Policy*: the costs of a company that belong to goods, how each is shared over the receipts, the
  account of the difference, and what is open for posting. Optional: a *Journal Entry* that moves the part of the goods
  sold to an account of its own. The profit is the same with it and without it.
- A settlement is prepared by one person and approved by another, posted in the background one document at a time, continued
  after a failure, compared with the books, and reversed as long as nothing left the goods at the new value. It works with
  the rights of the person who decided.
- The report *Settled Production Cost*, from the ledger's cost of goods sold to the settled one, by voucher, item, customer
  or channel; also for the goods that are left.
- `Production Settlement Line`, what a settlement gave to each sale and stock. *Sales Profitability* has a column *Settled
  Difference*, the *Advanced Profitability Statement* and `read_actual` have the events `COGS_SETTLEMENT` and
  `STOCK_SETTLEMENT`, and `read_allocated` answers with the kind *Production Cost Settlement*.

### Changed
- A cost a settlement holds is not free: *Allocation Run*, *Monthly Cost Allocation* and *Sales Cost Link* leave it out or
  refuse it and name the settlement, and a settlement refuses a cost one of them, or the *Temporary Allocation* of Financial
  Budget, already divided. What it left as cost of the period is free only after *Release Cost of the Period*.
- An hourly job looks at settlements that wait for ERPNext's own *Repost Item Valuation*. It posts nothing.
- A sale or a stock entry that is being stored while a settlement changes the value of its goods is refused and can be
  submitted again. ERPNext 15.62.0 would let the goods leave at the value from before.

Without an approved settlement no figure of an earlier version changes. No patch is needed; a migration adds the documents.

## 0.13.0 - 2026-12-27

### Added
- *Monthly Cost Allocation*: the approval keeps the key and the values of every ledger entry of the sheet's sources
  (*Ledger at the Approval*, a hidden field).
- **What a cost is, by its cost center and month** (CO-03, CO-04). *Classification Rules* on an account, a *Controlling
  Classification Version* that another person approves, the setting *Cost Classification* of the company (Legacy, Compare
  or Active; Legacy unless changed) and the report *Cost Classification*. In a company that is Active the statement, the
  sales, the capacity, the evidence of loading, the sheet, the runs and `epm.v1` read the version in force, by the cost
  center the cost was posted on. An applied run keeps what it read. See "How a cost is classified" in
  [docs/integration.md](docs/integration.md). In a company that is not Active no figure and no preview changes.
- **Cost retained on purpose** (CO-05). A *Monthly Cost Allocation* can say how much of an account and cost center stays
  where it is in the month, and why, also without any share. No run takes it and it is told apart from what is only left
  over and from what waits for evidence, on the sheet, on the run, in *Cost After Allocation* (*Of It, Retained on
  Purpose*), in a note of the *Advanced Profitability Statement*, and in `read_actual` (`retained`) and `read_allocated`
  (kind *Monthly Cost Allocation*). *Release Retained Cost* ends one decision and leaves the rest of the sheet. A sheet
  without such rows and a run beside none of them read as before. See "How the sheet of a month works" in
  [docs/integration.md](docs/integration.md).
- `read_actual` names the version it read in `classification_version`, a new key at the end of the head.
- `controlling.api.allocated_v1.read_allocated`, for an app that divides the same ledger: which cost an applied run or a
  *Sales Cost Link* already gave, by account, cost center and date. Whoever may not read the document gets neither its
  name nor its amount.

### Fixed
- *Reconcile Ledger* of an approved *Monthly Cost Allocation* works for who prepared the sheet. It was refused to everyone
  without the right to submit, because Frappe asks that right for the page's copy of an approved document. *Preview* writes
  on the approved sheet and is offered only to who may submit it.
- A new group on a customer's card changed *Customer Group* in the lines of runs that were applied long before (INT-02).
  ERPNext writes it into every document that links both, so the lines keep it as text now. It still follows a new name of
  the group. Lines that were changed before this version are not put back: nothing says what they had.
- An install asked `api.github.com` who owns ERPNext and stopped where that address is closed (INT-03, D-10). It names the
  owner itself now.
- **What a limited user could read** (CO-06). A user limited to some items saw the other items in the shares of runs, in the
  line items, in *Beneficiaries* and in the lines of *Cost Center and Statement Coverage*. The rows of a table inside a run,
  a cycle, a reading or a sheet could be asked for without the document, by a user limited to customers too. A prepared
  result of another user was given to whoever knew its name. All follow one rule now. A report whose figures do not name
  what limits the user is refused with the reason: see the table under rule 27 in [docs/integration.md](docs/integration.md).
- **A factory cost of the plan that was given to items only in part** (FB-03, D-11). While the plan says that a part is
  neither given nor kept on purpose, the *Advanced Profitability Statement* shows no planned cost and no planned profit for
  an item, a customer or a channel it could belong to. The undecided part and the whole company stay.
- An *Allocation Run* locked itself before its company, so of two people who approved at the same moment one could get a
  deadlock instead of an answer. It takes the company first, like every other approval.
- **One cost divided in both apps** (INT-01, D-19). A run left out what the Temporary Allocation of Financial Budget
  already split, but that setting could be enabled after the run. Financial Budget 0.11.0 now refuses that. A run is
  approved, and a cost linked to a sale, under the lock of the company that Financial Budget takes too, with the rules
  read as they are committed then, so of two people at once one decides and the other is told why not. Overlaps from
  before are named with their document, cost center and dates in *Cost After Allocation*, *Cost Center and Statement
  Coverage* and the *Advanced Profitability Statement*, whose view after allocation is *PARTIAL* until they are resolved.
  Nothing is deleted, and the views of the ledger are not affected.
- The cost of goods sold named the batch on the delivery as its own, also when the goods share one value with other batches
  of the stock. `batch_no` and `manufacturing_document` of a *COGS_COMPONENT* row are now those the cost came from, and
  empty when it came from several. The amounts are the same. Two fields are added to the row, see
  [docs/integration.md](docs/integration.md): `issued_batch_no`, the batches that left, and `cost_source`.
- Goods that left at no value a stock that had one are named, and the answer is *PARTIAL* (`ZERO_COST`): in the actual of
  the contract, *Sales Profitability* and the *Advanced Profitability Statement*. ERPNext v15.62.0 does so when it picks
  the batch itself, since it values the entry before it makes the bundle. Nothing is put in place of the missing cost.
- *Reconcile Ledger* did not notice an entry posted after the run was applied: it looked only at the entries the run had
  moved. It now reads the sources again and compares the keys first, then the values. New, changed and cancelled entries
  are listed with their voucher and the difference, also when they add up to nothing. Nothing is applied from there. A
  setting, a link to a sale or evidence that changed is told apart from the ledger. A sheet approved by an earlier version
  kept no list: it says so and is never called unchanged.

### Changed
- A migration adds the fields that are missing and no longer puts back the label, the options or the place a site gave
  to one of ours. A field of the same name that is not ours is left as it is and logged.

## 0.12.0 - 2026-12-27

No new field or document, and nothing is posted. Applied runs keep their figures; a preview made by an earlier version
is refreshed before it is approved when its figures are others now.

### Added
- *Advanced Profitability Statement*, by the lines of a *Financial Statement Template*: the filter *Classification*. *As
  Published*, the default, puts the plan and the actual on the lines the plan was published with, so a mapping changed
  since then moves neither. *Current* puts both on today's lines and names what moved. Needs Financial Budget 0.10.0;
  with an older one, or for a release made by one, the report reads as before and says so. See rule 27 in
  [docs/integration.md](docs/integration.md).

### Fixed
- *Allocation Run*: the loading an approved *Loading Evidence* names an account for was shared among all accounts of the
  same component by their cost. 80 of gas on the goods, beside 300 of maintenance and 100 of gas, held 60 of the
  maintenance and 20 of the gas. It is now held on the gas alone. Loading that ERPNext marks names no account and is
  shared as before. What the evidence names over the account's cost in the ledger is said and holds as much other cost
  of the department, on nobody's name.
- An applied run records which account it held that loading on. A run approved before does not say, and none is made up
  for it: see rule 25 in [docs/integration.md](docs/integration.md).

### Changed
- *Allocation Run*: what is left of a cost loaded on goods is allocated once every cost on goods of its month is proven,
  by ERPNext's marks or *Loading Evidence*, and the run has the whole month. 240 of 400 on the goods leaves 160 for the
  products instead of holding it. In any other month it waits for review as before. **This changes the figures of new
  runs** on every version of ERPNext, for cycles that give such an account to products: rule 26 in
  [docs/integration.md](docs/integration.md) says what is proven and how to keep idle cost off the products.
- Starting a period that is applied already says so when goods made since then carry cost that nothing answers for.

## 0.11.2 - 2026-12-27

No new field or document, and nothing is posted.

### Fixed
- *Allocation Run*: **Cancel** on the form of a run that a *Monthly Cost Allocation* made asked to cancel the sheet first,
  which the sheet refuses while its run is applied, so the run could be reversed from the list only. The form now leaves
  the sheet out: the run is reversed with the same rights and checks, and the sheet says *Reversed* and can be run again.
- *Advanced Profitability Statement*: a plan that *Financial Budget* gives as posted but cannot divide (status *CONFLICT*
  after allocation) was shown as a plan of zero. It is now no plan, and the message says why.
- *Advanced Profitability Statement*: a cost ratio that rose was green, because the colour followed the sign of the
  number. The colour now says better or worse for the profit, and a ratio, for which no template says which way is
  better, has none.
- *Advanced Profitability Statement* by the lines of a *Financial Statement Template* shows that template as *Financial
  Budget* does. Costs were negative although the template says they are positive, a *Detail Only* line had a row, an
  ordinary line of nothing had none, ratios had a difference, and rows of quantities, stocks and cost centers stood
  among the lines of the template; those rows are with the *Profitability Lines*, which did not change. Sums, entries
  and the data contract keep the effect on profit.

## 0.11.1 - 2026-12-26

Corrections for ERPNext v15.62.0. No new field or document, and nothing is posted.

### Fixed
- *Loading Evidence* was not read where the additional costs of a stock entry lack `has_operating_cost` or
  `operation_id`, as in ERPNext v15.62.0: *Cost After Allocation*, allocation runs and `read_actual` took such a cost as
  unproven. What ERPNext marked is now read by the columns the version has, and what a person proved is read in any.
- The cost of goods sold kept only the last of several proofs for one entry, department and component. They add up.
- Evidence was read for stock entries of another company, when its caller had asked for one company.
- An account loaded on goods was held for review in every period of such a version, also when no goods of the month
  carried an additional cost. It now waits only in a month with a cost that nothing proves, and the run names the
  entries and the amounts.
- A reversed run's reading of an entry was used again although its evidence is another now.
- A row that sells goods of several batches of one value named the last batch of its bundle on every cost component. All
  of them are followed, and `batch_no` is empty unless one batch is proven. The amounts were right and are the same.
- Batches and serial numbers with a value of their own: a transfer or a return of several in one row took the parts of
  the last, or of the whole row, for each. Each has its own, unless ERPNext brought them in at one rate.
- One entry of the stock ledger is named once in the reference of a component.
- Goods that come back at another value than nothing, after a sale the ledger wrote at nothing, keep that value.

### Changed
- A cost on goods without a mark or evidence holds the accounts it may have come from in newer versions too, and its
  credit on the goods goes to no product. Until now it was only noted in *Production Cost*.
- *Cost After Allocation* counts it in the cost loaded without a known department.

## 0.11.0 - 2026-12-26

Phase 1 of the plan with Revenue Budget and Financial Budget: the sales channel on the sale itself, one sheet for the
allocation of a month, and one statement for the plan and the actual. New fields and documents: run `bench migrate`.
A cycle that uses none of the new settings gives the figures and the fingerprint it gave in 0.10.1, and no applied run
is changed.

### Added
- *Sales Channel*, a field of every row of a sales order, delivery note and sales invoice. It is never concluded from a
  cost center, a customer or a currency. A key figure and a segment may be of one channel, and *Customer Allocation
  Scope* can be *Sales Channel*. A company can refuse sales whose rows name no channel.
- *Monthly Cost Allocation*: the expense entries of a period, the shares a CSV or Excel file proves, the documents made
  from them and a reconciliation of each source. It prepares key figures, readings and a cycle, or uses again those
  that already say the same; the *Allocation Run* does the rest. It can make a *Cost Center Allocation* before posting,
  and after it moves only the difference to the proven shares.
- *Loading Evidence*: which posted cost was put on goods by hand, where ERPNext left no mark of an operation.
- The cost of goods sold divided into materials, packaging and conversion, followed through the stock ledger.
- Report *Advanced Profitability Statement*: plan, actual, variance and last year, before and after allocation, by
  cost center, item, customer, channel and month, with the entries behind every amount.
- In the same report: the net quantity on its own line, what the factory spent beside what was loaded on goods in the
  views of the ledger's centers, and on request the opening stock, production and closing stock of the items.
- `controlling.api.epm_v1.read_actual`: the actual figures for other apps, by the contract `epm.v1`, with the rights of
  the user who asks.
  Its events, cost components, statuses and severities are those of `revenue_budget.api.epm_v1`: a sale is its price
  before discount and its discount, a return is an event of its own, and quantities are rows without an amount.
- A key figure reading may name the customer of an item, and a segment may take the customers from it.

### Fixed
- *Production Cost*: ERPNext 15 now keeps the price of the stock unit on a single level order. It was divided by the unit's
  factor once more, so the standard price of a material bought by the box was wrong.
- Two readings of one key figure approved at the same moment were both accepted, and their quantities added together.
- A report opened from a link ran before all of its filters were set, and could refuse dates that were right.
- The Arabic of a few common words of ERPNext was replaced on every screen; they keep ERPNext's own translation again.

### Tests
- The two examples of the plan are built in full, each also with goods valued by materials and packaging only. The
  second has exports in two currencies, a return, an opening stock, a discount agreed on the total and an exchange gain.
- `uat_monthly_race`: two people at the same moment on two connections. `uat_monthly_load`: 300 items over 2 months.

## 0.10.1 - 2026-12-23

What a user limited to some customers can take out of the site. Found by exporting the files the browser asks for: a
user of one customer could export the shares of all of them. No figure, fingerprint or applied run changes, and nothing
changes for a user without such a limit. No new fields; `bench migrate` is not needed, restart the bench.

### Fixed
- An *Allocation Run* names customers in its tables, or gives cost straight to them, and Frappe filters a document only
  by its own links. A user with a User Permission on Customer, Customer Group or Territory could read and export every
  customer's share from it. Such a user no longer sees a run that divides cost among customers, or gives it to one of
  the others; nor a cycle, a key figure reading, a line item or a sales cost link that names one of the others. Their
  own line items are still there. Preparing such a run is refused too, for the preview would show the figures.
- *Cost Center and Statement Coverage* and *Cost After Allocation* leave out the documents of customers the user may
  not see, and say that the result is not the whole company. The ledger's lines showed them with their amounts.
- *Sales Profitability* by sales of the period: the cost of goods delivered and not invoiced, in the note above the
  report, counted every customer's.

### Tests
- `test_epm_exports`: the files of the Export button and of the lists, as CSV and Excel, through the request the browser
  sends and read back; prepared reports; an export without the right. Six of its ten cases fail on 0.10.0.
- One item in both channels is followed through approval and reversal, not the preview only, in both orders of its
  steps; so is a cost on a center that sells nothing. The preview's shares, the line items, the reports and the files
  agree.
- The example of one item in two channels is built with all its goods received first. Built by hand on a site without a
  scheduler, its export sale had no cost: ERPNext had put the revaluation in a queue. The tests never saw it.
- "The books did not change" compares every column of every row of both ledgers. It compared counts and sums.

## 0.10.0 - 2026-12-23

The part of plan v4 that belongs to this app: whose customers a channel's cost belongs to when several channels sell
the same item, and the January 2027 example. New fields: run `bench migrate`. A cycle that does not use the new
setting gives the figures and the fingerprint it gave in 0.9.0, and no applied run is changed.

### Added
- *Customer Allocation Scope* on a segment that divides its items among customers. *Source Cost Center Sales*: only
  what was sold on the segment's own cost center, or on one under it, by the cost center of the invoice's row. Before,
  local freight of 36,000 on an item gave 9,000 to an export customer who bought the same item. *All Company Sales*,
  or blank, stays as it was.
- The preview names the scope, what other centers sold and was not counted, returns booked on another center than
  their sale, and sales with no center of the company. An item with such a sale keeps its share without a customer.

### Changed
- *Production Loading Review* of an Allocation Run is labelled *Review Notes*: it also names customers, channels and
  sales now. The field is the same.

### Fixed
- A run prepared in one language could not be approved in another when it had review notes: the translated notes looked
  like a change of the ledger. They are compared in the language of the preview now.
- *Cost After Allocation* could not choose a finance book: it always showed the default one, so a company that keeps
  another book did not find its ledger there. It has the filters of ERPNext's own statements now. A run reads the
  default book. It is left out as a whole, and named, when it allocated entries the chosen book does not have.

### Tests
- `test_epm_channels`: the January 2027 example with settings only, then one item in two channels. The restricted case
  was written first and failed on 0.9.0 with 20,250 / 6,750 / 9,000 instead of 27,000 / 9,000 / 0.
- `test_epm_v4`, and new cases in `test_allocation` and `test_profitability`: the pool of A06 with a merged line, a
  standard allocation that starts inside the period, three months of changing weights, a zero basis, commission given
  back, freight accrued then billed, trade and payment discounts. No earlier expectation changed.
- `controlling.tests.channels.create` builds the example on a test site, to try by hand.

### Not in 0.10.0
- Choosing other cost centers than the source for the sales. No case needed it: an earlier segment brings the cost to
  the channel's center, see rule 23.

## 0.9.0 - 2026-12-23

The part of plan v3 that belongs to this app: its January example and the cases V3-C01 to V3-C06 with real documents,
the item and customer of one amount, and what the coverage report lacked. New fields: run `bench migrate`. A cycle
that does not use the new setting gives the figures and the fingerprint it gave in 0.8.1.

### Added
- *Divide Each Item Among Customers By* on a step to items: Quantity or Net Amount, from the sales invoices of the
  run's period less what came back. The run shows the division under *Customers of the Items*, and each line item has
  its item and its customer. Before, a cost given to an item had no customer in *Sales Profitability*, and one given
  to a customer had no item.
- *Cost Center and Statement Coverage*: how much of Profit and Loss has a known item, customer, or both; vouchers of
  each measure and its covered amount; the reasons `CC_DISABLED` and `GL_SPLIT_CONFIRMED`; filters by project,
  document currency and proof; and on the lines the mapping rule, the exchange rate, the amount in the account's
  currency and what is left to the Temporary Allocation. The version of the statement mapping is in the message.

### Changed
- In that report a chosen reason is shown whether or not *Only Exceptions* is ticked. `RUN_CONSUMED` with the tick,
  which is there by default, gave an empty list.
- A user limited to some customers does not read the lines of the others. *Cost After Allocation* and the capacity view
  then say that the result is not the whole company.

### Tests
- `test_epm_january`: work orders, job cards, manufacture entries, invoices, freight links and runs of the example,
  rolled back. Operating profit is 7,000 by center, item and customer, and no run adds a ledger or stock entry.
- `test_coverage.test_every_role_opens_every_view`: the summary has eight rows instead of five, with the three new
  measures. No other expectation changed.

### Not in 0.9.0
- Reading the detailed plan beside the actual: it needs the contract of Financial Budget and Revenue Budget.

## 0.8.1 - 2026-12-22

From trying the new field and report of 0.8.0 on screen. No figure of an allocation changed.

### Fixed
- The effect of the other reading, in the review notes, is said in words: *Loaded from 400.0 to 0.0*. The arrow
  between the two numbers pointed backwards in Arabic, so a fall read as a rise.
- *Allocation Runs Over Several Months* leaves both amounts empty where the run kept no record to work them out
  from. It showed 0.00, as if nothing had been held. Dates and column titles are no longer cut off, and the reason
  is on the page without scrolling.
- *Refresh Preview* raised an error in the browser on every use, since 0.2.0, and stayed disabled when the refresh
  was refused.

### Tests
- The notes are expected in words (`test_epm_months`, `test_two_months`), and the amounts of a run without a record
  are expected empty, not zero. No other expectation changed.

## 0.8.0 - 2026-12-22

From the review of 0.7.2 (Controlling_072_Monthly): eight of its twelve cases failed, of one cause, and the owner
settled three open questions. A new field on Allocation Run: run `bench migrate`.

### Changed
- Loading meets cost of its own calendar month, by the posting dates of the stock entry and of the ledger line. It
  used to meet any cost of the period, so two coins of November held 700 of December when both were read together.
  A period of several months now gives what each month gives alone. Loading no cost of its month answers for is
  named in the review notes with its entry, component, amount and month. It goes to no other month, is not written
  off and is not called rounding.
- What a run held after a move between centers is recorded by month (`received` in `loading_met`), so a late credit
  under a run of several months is weighed against its own month. For older runs the month is not known, and such a
  credit waits as before.
- Whole coins are settled within a month: the split of one month's entries does not depend on another's.
- A cycle made again after its run was reversed reads the stock entries as that run recorded them. When today's
  workstations say otherwise, the review notes show the department, rate, components and the effect on every figure.
  *Read Loading Again With Today's Workstations* chooses the other reading, and the run keeps the choice. It used
  to read today's workstations and say nothing. Where a reversed run kept no reading, the notes say so.
- The refusal of a step to products that takes the ledger's credit for loading names the amount, account, center,
  entries, step and how to set the filter. Other credits are allocated as they were.

### Added
- *Allocation Runs Over Several Months*: a list, for reading only, of applied runs whose figures may differ under
  the rule above. Nothing is reversed by it.
- A review note on supplier invoices dated in an earlier month than they are posted in. They stay in the month of
  posting: there is no path yet to settle one with the loading of an earlier month.

### Tests
- `test_run_without_a_record`: a run with no record holds the new cost of the loading's own month only.
- `test_entry_met_in_part`: 300 of November's loading left open no longer holds December's cost.
- The in-memory loading of `test_epm_review` and `test_epm_overlap_history` comes from dated stock entries: one
  total for two months has no month to belong to. No figure they expected changed.

## 0.7.2 - 2026-12-22

From the review of 0.7.1 (Controlling_071_Followup): five of its twelve cases failed, of four causes. No new field:
a site already on 0.7.0 or 0.7.1 needs no change of its tables.

### Fixed
- A credit no run recorded is taken off what products got of the same period, step and kind of line only. With
  November's wages wholly held and December approved apart, a late credit of November took 200 off December's cost.
- A credit no step to products takes (of a project the step leaves out, split by the ledger, left to the temporary
  allocation, or the ledger's own credit for loading) uses none of that room. It used to when its entry was
  read first, so the entries' names decided what an item cost.
- Coins a run of 0.7.0 put on the wrong stock entry, or on none, are matched when the run is read, with what is
  left open in its own period and nothing else. A single coin of November held all of December's power. When the
  amounts do not prove which entry they belong to, the approval stops with the run, the entries and what to do.
- A stock entry cancelled after the run that met its loading stops the approval when part of the run's period is
  made again too. Entries of the run's other months do not.

### Changed
- `loading_met` on Allocation Run has a third key, `dates`: the posting date of each stock entry it met. For runs
  approved before 0.7.2 the date is read from the stock entry. No approved run is rewritten.
- The tests' in-memory ledger is dated by month and records runs by step and line. No figure they expected changed.

## 0.7.1 - 2026-12-22

From the review of 0.7.0 (Controlling_070_Followup): four of its eight cases failed. No new field: a site already
on 0.7.0 needs no change of its tables.

### Fixed
- A credit that offset held cost of its account came back alone: made again, November gave the item -200, and
  with December 500 for 700. A step now records every ledger line it counted and moved nothing from, in a line
  of no amount, and decides it once.
- A credit no run recorded, on an account whose cost a run held (posted late, or offset by a run of 0.7.0),
  lowers what products got of that account and never more. The rest waits with the held cost, and is named in the
  review notes.
- Loading an applied run met is matched with the stock entry it came from. It was taken off the total of its
  department and component, so a new rate, center or split on the workstation left November's loading open for
  December's cost. Entries are read as the run read them; when an entry's amount changed, or it was cancelled, the
  approval stops with the numbers of the run and the entry.
- Loading is read in whole coins that add up to each stock entry and to each department and component. The last row
  used to take the coins lost in rounding, whatever its component was, and lost them when there was no row.

### Changed
- `loading_met` on Allocation Run keeps two lists, `met` and `loading` (all the period's loading as the run read
  it). The one list of 0.7.0 is still read, and never rewritten.
- A stock entry cancelled after the run that met its loading blocks the approval. It was a review note.
- `test_epm_holds.py` and `test_two_months.py` follow those two; no figure they expected changed.

## 0.7.0 - 2026-12-22

From the review of 0.6.3 (Controlling_063_Followup): six of its eleven cases failed. New stored fields: run
`bench migrate`.

### Fixed
- Holds go with the cost through splits, merges and later moves, in the proportion the cost is split. The first
  branch to reach a product used to take the whole hold, so an item's cost changed with the order of
  independent steps.
- What an applied run held is kept apart from what its percentage left. An overlapping period used to match the
  loading of the period with every open balance of the lines already taken: December was held for November's
  loading, or not held for its own.
- Lines a run held in full, which had no record, are decided by that run too; an overlapping run held them, and
  the cost of the next month with them, again.
- Pending review is what is left of each account after its confirmed loading, not a second rounding: a coin of
  loaded cost could reach a product.

### Added
- An applied run records its holds (`loaded`, `pending_review`, `unclassified_held` on Management Accounting Line
  Item, in lines of no amount) and the stock entries whose loading they answer for (`loading_met` on Allocation
  Run). A held ledger line that is cancelled or reposted asks for the run to be reversed, like a moved one.
- Runs approved before are left as they are. Their holds are rebuilt when the amounts they moved prove them, and
  the review notes say when they cannot be.
- Tests: the eleven cases of the review as delivered (`test_epm_loading_paths.py`, `test_epm_overlap_history.py`),
  `test_epm_holds.py` (70/30, smallest coin, merge, cost returned, late documents, reversal, runs without a
  record) and `test_two_months.py` (November and December on a site with real documents).

### Changed
- `test_epm_review.py` reconciles each step's holds with the reservation alone; the part earlier runs used up,
  which it added, no longer exists.

## 0.6.3 - 2026-12-21

From the review of 0.6.2 (pre-allocation pass), scenarios A to N.

### Fixed
- Balance sheet lines were allocated. ERPNext puts the default cost center on cash, stock and opening lines; a
  step from that center, or a group above it, moved them to its targets. Only Profit and Loss lines are read now.
- The pre-allocation pass shared loading over every account a step matches, also cost that only goes to centers
  no step takes on to products. Cost that does reach goods then took too little: a hold that belongs to it was
  never made. Only cost a step can bring to a product (directly or through later steps) takes part now, without
  split lines left to the ledger or project lines left out.
- With an applied run of the cycle on part of the period, what that run left out of its lines fell on the other
  lines of the period: an overlapping run held them again. The taken lines now keep their part first.
- A step to products that took the ledger's credit for operating cost loaded on goods (Expenses Included In
  Valuation, on the goods' center) took the loading off the products a second time. It is now a problem that
  blocks approval until the account is left out of the step.

### Added
- A review note names loading above the cost of the component's accounts, for reconciliation.
- `controlling/tests/test_epm_review.py`: scenarios A to M, each with a reconciliation by original department
  and account. Site tests of a full manufacturing cycle to item profitability with its lifecycle, and of the
  credit for loading.

## 0.6.2 - 2026-12-21

Owner decision: keep the precautionary hold of unclassified accounts apart from confirmed loading; make the
result independent of the order of the steps.

### Changed
- A pre-allocation pass, before any step, sums the cost any step may take by origin department, account and
  loading component. Classified accounts of one component together meet the confirmed loading first; the rest of
  the component is pending review. Loading no classified account absorbed, and loading of unknown component, is a
  separate precautionary balance over the unclassified accounts that never uses up confirmed loading. Every amount
  is shared over the accounts by their cost and used once, so the step order and the account filters of the steps
  no longer change what is eligible.
- Each step shows Confirmed Loaded, Unabsorbed Cost Pending Review, Unclassified Cost Held and Eligible for
  Allocation apart (`held` still totals every hold).

### Added
- `controlling/tests/test_epm_loading_order.py`, the owner's acceptance cases, and a site test of two product
  steps in both orders.

## 0.6.1 - 2026-12-21

From the follow-up review of 0.6.0 (Controlling_060_Followup): five acceptance cases failed.

### Fixed
- Cost an allocation to products left out (already in goods, or held for review) stays out for every later
  step of the cycle. A second step on the same source took it all again.
- Loaded cost is matched by the department it was posted in, wherever earlier steps moved it. Moved to another
  department and then to items, labour already in goods reached the items again.
- An account with no *Loaded Through Operation Rates As*, in a department whose operations loaded goods, is held
  up to that loading and named for the accountant, instead of moving in silence.
- An ERPNext that marks no loading no longer lets cost declared as loaded through operation rates reach items:
  it is held for review. Not knowing what goods carry is not knowing that they carry nothing.
- Financial Budget installed but not importable is unreadable, not absent: its scope is held with the reason.
  Only a version whose package has no temporary allocation module is taken as having none.

### Changed
- `controlling/tests/concurrency.py` fails on any error that is not a refusal, checks the refusal's reason, the
  losing session's own wait, that the approval setting is restored and nothing is left, and a new preview after
  reversal.

## 0.6.0 - 2026-12-21

From the EPM review of 0.5.0 (patch reviewed and kept in `cb99966`, then completed).

### Changed
- Financial Budget's temporary allocation is decided line by line by its own rules (scope, line, dates, actual),
  no longer by blocking the whole center. The rules read are stored on the run; unreadable rules hold the lines.
- Allocations to products leave out cost the operations already loaded on goods for the same department and
  component, and hold the difference for review. New account setting *Loaded Through Operation Rates As*.
- A step takes a ledger line once across overlapping periods. A run that moves nothing says why.
- Production Cost tells an ERPNext that marks no operating cost from an entry made before the marks.

### Added
- Permanent tests of the seven review cases, A08 dates and scopes, double loading, key figures, two carrier
  invoices, books before and after each stage, and `controlling/tests/concurrency.py`, two sessions approving
  at once on a test site.
- Patch `v0_6.refresh_open_previews`: previews made before 0.6.0 must be refreshed. Approved runs are untouched.

## 0.5.0 - 2026-12-20

### Added
- **Cost After Allocation** shows the operating cost loaded on goods at the department of each operation. ERPNext
  credits it on the cost center of the goods, so departments looked as if nothing had been charged. What is left in a
  department is the cost no product carried. Loading without a known operation stays where it was posted, and is said.

## 0.4.1 - 2026-12-20

### Fixed
- Production Cost shows the item's own stock unit. An order made by a program, not in its form, can hold the default one.

### Added
- `controlling/tests/factory.py`: a simulated factory of five months, 101 production orders and its month-end work, with
  an independent calculation of every figure. `bench --site <test site> execute controlling.tests.factory.create`, then
  `controlling.tests.factory.check`.

## 0.4.0 - 2026-12-19

Cost of production, from the orders' own documents. Nothing is posted and no production document is changed.

### Added
- Report **Production Cost**, with four views: orders (cost incurred, goods, cost in process, what to review),
  operations (hours and cost of each department, and what was loaded on the goods), differences from the
  standard (price, usage, rate, efficiency, and what cannot be compared), and department capacity (worked
  against normal hours, unused capacity, spending against the ledger).
- **Activity Price**: the approved hourly price of a department for a period, from its normal hours and its
  planned fixed and variable cost. Changing today's rate never changes how an old order is explained.
- Workstation field **Cost Center** and account field **Cost Behavior**, inherited by child accounts.

### Changed
- **Separate Allocation Approver** also covers activity prices.

## 0.3.0 - 2026-12-19

Profitability of sales, on the same ledger lines and allocation runs. Nothing is posted to the ledger.

### Added
- Report **Sales Profitability**: net sales, cost of goods sold, freight, commission and profit by item, item
  group, customer, customer group, territory, cost center, month or sales document, down to the ledger line.
  By posting period it equals the Profit and Loss statement; by sales of the period it follows each sale to
  the costs posted for it later, and to the part of its estimates no document covers yet.
- **Sales Cost Link**: ties a row of a carrier's or partner's document to a shipment, a delivery or an invoice.
  It is opened from the purchase invoice or journal entry, and never keeps a document from being cancelled.
- Account field **Profitability Component**, inherited by child accounts.
- Company field **Cost to Serve Divided By**: weight, net amount or quantity.

### Changed
- `coverage.read` lines also carry `rows`, the document rows that prove them, and accept `vouchers` as a filter.
  Data contract stays 1.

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
