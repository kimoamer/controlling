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
| 0.4.0 | Workstation · `controlling_cost_center` | Set by a Manufacturing User, who keeps the workstations | The department of an operation's hours |
| 0.4.0 | Account · `controlling_cost_behavior` | Set by the accountant, inherited by children | Fixed or variable cost of a department |
| 0.4.0 | Activity Price | Normal hours and planned cost, approved once for a period | The standard rate of an operation |
| 0.4.0 | Report *Production Cost* | Work orders, job cards, stock entries, both ledgers, and `coverage.read` for capacity | Cost, process, differences and capacity |
| 0.5.0 | Report *Cost After Allocation* · Loaded on Goods | The operation on each cost row of a stock entry, its workstation's cost center, and `coverage.read` | Cost a department did not charge to goods |
| 0.6.0 | Account · `controlling_loading_component` | Set by the accountant, inherited by children: Labour, Electricity, Consumable or Rent | The workstation rate that already puts this cost on goods |
| 0.6.0 | Allocation Run · `temporary_allocation`, `review_notes`; segment · `temporary`, `loaded`, `retained` | Calculated | What Financial Budget splits, what goods already carry, what an earlier run took |
| 0.9.0 | Allocation Segment · `customer_basis` | Set in the policy, for a step to items | By what each item's share is divided among its customers |
| 0.9.0 | Allocation Run · Customers of the Items; line item · `customer` | Sales invoices of the run's period | The item and the customer of the same amount |
| 0.10.0 | Allocation Segment · `customer_allocation_scope` | Set in the policy, with `customer_basis`; the center is `Sales Invoice Item.cost_center` | Whose sales divide an item's share: the company's, or the source cost center's |
| 0.11.0 | Sales Channel; `controlling_sales_channel` on the rows of Sales Order, Delivery Note and Sales Invoice | Set by the seller, copied from order to invoice | The channel of a sale; never concluded from anything else |
| 0.11.0 | Company · `controlling_require_sales_channel` | Set by the company | Whether a sale without a channel is refused |
| 0.11.0 | Statistical Key Figure · `sales_channel`; Allocation Segment · `sales_channel` | Set in the policy | Whose cost a step divides, and by which weights |
| 0.11.0 | Key Figure Reading Value · `customer` | The evidence of the reading | The customer of an item's share, with `customer_basis` = Key Figure |
| 0.11.0 | Monthly Cost Allocation | `coverage.read`, a file, a trial of the run | Key figures, readings, a cycle and its run; before posting, a Cost Center Allocation |
| 0.11.0 | Loading Evidence | Additional costs of stock entries without a mark | What goods already carry of a posted cost |
| 0.11.0 | Item Group · `controlling_material_component` | Set by the accountant, inherited by children | The part of a material in the cost of goods sold |
| 0.11.0 | `controlling.api.epm_v1.read_actual` | `coverage.read`, the runs in effect, the sales rows | Rows of the contract `epm.v1` |
| 0.11.0 | `read_actual(stocks=1)` | The stock ledger: its last balance before each day, and what stock entries made | Rows `OPENING_STOCK`, `PRODUCTION`, `CLOSING_STOCK` without an effect on profit, for the whole company only |
| 0.11.0 | Report *Advanced Profitability Statement* | `read_actual`, and `read_released_plan` of Financial Budget when it is installed | Plan, actual and variance |
| 0.13.0 | `read_actual(components=1)`: `issued_batch_no`, `cost_source` | The stock ledger | `batch_no` and `manufacturing_document` name what the cost came from; `issued_batch_no` the batches that left; `cost_source` is `SINGLE`, `MIXED` (goods that share one value) or `UNPROVEN` |
| 0.13.0 | Issue `ZERO_COST` of `read_actual` | Entries of the stock ledger with a quantity out and no value, of a stock that had one | The answer is `PARTIAL`, the documents are named |
| 0.13.0 | `controlling.api.allocated_v1.read_allocated` (`controlling.allocated.v1`) | Applied runs and *Sales Cost Links* | The cost already given, for Financial Budget's check of its Temporary Allocation |
| 0.13.0 | Issue `DOUBLE_ALLOCATION` of `read_actual(view="AFTER")` | `given_twice` | Cost that the Temporary Allocation splits as well; the answer is `PARTIAL` |
| 0.13.0 | Company · `controlling_classification_mode` | Set by who may approve a version: Legacy (the default), Compare or Active | Whether the readers use the account's own value or the approved rules |
| 0.13.0 | Account · `controlling_classification_rules` (rows of *Controlling Classification Rule*) | Written by who may prepare a version, on the account or from the version | What a cost is on a cost center from a month on. In preparation: no reader uses it |
| 0.13.0 | Controlling Classification Version | The rules and the own values of the company's accounts, approved by another person | The rules in force. The last approved version, and nothing else, is read when the company is Active |
| 0.13.0 | Allocation Run · `classification` (hidden) | Calculated | What the run read for each account, cost center and month it decided about; it stays so until the run is reversed |
| 0.13.0 | Report *Cost Classification* | `coverage.read`, the rules in force or those in preparation | What each cost is, what it was, by which rule and why |
| 0.13.0 | `read_actual`: `classification_version` | The version in force | Empty unless the company is Active |
| 0.12.0 | Report *Advanced Profitability Statement* · *Classification* | `read_classification` of Financial Budget (`epm.classification.v1`) when it is installed | Plan and actual on the lines of the release, or both on those of today |
| later, only if the report proves the need | Derivation Rule | Lines with `CC_DEFAULT` or `CC_MISSING` | Proposed cost center |
| in Financial Budget | Plan Version | Run results by contract | Plan and its release |

## Rules

- A document never reads GL Entry itself, except to compare stock accounts with the stock ledger. A new reason is added to `coverage.REASONS` and to the report in the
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
7. If a ledger line behind a run, moved or held by it, is cancelled or reposted, new runs of that period wait
   until it is reversed.
8. Financial Budget's temporary allocation is read line by line with its own rules: source center, statement
   line or income/expense scope, dates and "allocate actual". A line it splits is left to it and shown apart;
   another line of the same center is allocated. The rules read are kept on the run, so a change of them
   refuses the approval. If they cannot be read, every P&L line of the run is held and the reason is shown.
9. A step takes its share of a ledger line once, whatever the period: an overlapping period finds it taken.
   When nothing moves, the run says why: taken by an earlier run, below one coin, or sources adding up to zero.
10. To products (any beneficiary that is not a cost center), a department's cost of one component (labour,
    say) is matched with what its operations loaded on goods for that component in the period. That part is
    already in the value of goods, sold or in stock, and goes to no product again. The difference is allocated in a
    month that is proven whole, and held for review in any other, never in silence: the review notes give the
    cost, what the goods carry of it and the rest (0.12.0, see 26; until then it was held in every month).
    This is decided once, before the steps (0.6.2): cost any step may take
    is summed by the department it was posted in, account and component, and what is reserved goes with the
    cost, wherever earlier steps move it (13).
    What one step leaves out stays out for the rest of the cycle. An account with no
    component, in a department whose operations loaded goods, is held up to that loading until it is set. Loading
    whose component cannot be proven (no split of the hour rate, or the order's rate differs from the
    workstation's today) holds as much of the department's cost. The data
    contract with ERPNext is the operation, workstation and amount on each operating cost row of a stock entry, and
    *Loading Evidence* for a cost ERPNext does not mark. ERPNext v15.62.0 has neither `has_operating_cost` nor
    `operation_id`: evidence is read there all the same (0.11.1). In a month with a cost on goods that nothing
    proves, or a corrective cost without its operation, accounts with a component wait in full, whatever their
    department. The others wait only for what the month's cost of those accounts is short of it. An entry
    without any additional cost holds nothing.
    Since 0.6.3 only cost a step can bring to a product counts in that pass: cost that only goes to centers no
    later step takes to products, split lines a step leaves to the ledger and project lines it leaves out do
    not take part of a reservation. Loading above the cost of its accounts is named in the review notes, for
    reconciliation with the Production Cost report.
11. Only Profit and Loss lines are allocated (0.6.3). ERPNext puts a cost center on cash, stock and opening
    lines too; they are balances, never a cost to allocate.
12. ERPNext credits operating cost loaded on goods on the cost center of the goods. That credit is the
    loading itself: a step to products that takes it is a problem, and the run cannot be approved until the
    account is left out of the step.
13. Holds go with the cost (0.7.0). A move between centers takes the holds of the cost in the proportion it
    splits it, and they add up where branches merge; no branch meets them first for being earlier, so an item's
    cost does not depend on the order of independent steps. Goods carry the loading, so a branch no later step
    takes on to products gets holds only when the others have no room; what then meets no product is said in the
    review notes. A step's percentage applies to what is left after the holds.
14. An applied run records what it decided (0.7.0): a Management Accounting Line Item of no amount for each
    held line, with its loaded, pending and unclassified parts, and on the run the stock entries whose loading
    those holds answer for. A later run of the cycle over any overlapping period leaves those lines and that
    loading to it. What a percentage left in a line is not a hold, and takes none of the new loading. Loading
    that met no cost stays open in its month, and a late cost of a component in a month already applied waits for
    review.
    Reversing a run takes its record out of the count. To decide a held line again, reverse the run.
    Lines a step counted and moved nothing from, a credit that offset held cost for one, are recorded too (0.7.1),
    with no hold. No report counts lines of no amount.
15. Runs approved before 0.7.0 have no such record and are never rewritten. For a line one run and one step
    took from, the hold is rebuilt as amount - moved / percentage, when the run is inside the period and the
    loading can explain it; the review notes say so. Otherwise they say it cannot be proven, and the new cost of
    a month is held for all of the loading of that month: more than needed perhaps, never less.
16. Loading is matched by stock entry (0.7.1). The run keeps how it read the entries of its period, in whole coins
    of the currency; a later run reads them the same way, whatever the workstation's rate, split or center is by
    then. An entry with another amount cannot be matched, nor one dated in the period that was cancelled: the
    approval stops until the run is reversed, whichever part of the run's period is made again (0.7.2). An entry
    of a month outside the period is not looked for. A run of 0.7.0 kept only what it met: an entry it met whole
    is matched whatever its component is read as now; one met in part, and read otherwise now, stops the approval.
    It also rounded each entry alone: coins its record has on the wrong entry, or on none, are matched when they
    are all that is open in the run's own period, and stop the approval otherwise.
17. A credit on an account whose cost a run held, dated in the run's period and not recorded by it, lowers what
    was allocated of that account to products; the rest waits as a negative pending review. Only what was allocated
    by the steps that take the credit counts, out of lines dated in the credit's period: the days all the runs
    over its date cover (0.7.2). So two months approved apart are two periods, and two approved together are one.
    A line no step to products takes uses none of it. Credits of other accounts are allocated as they are.
18. Loading meets cost of its own month (0.8.0): the calendar month of the stock entry's posting date and of the
    ledger line's, within the dates of the run. Only the matching, the holds and their record go by month; weights,
    key figures and fixed amounts are still those of the whole period. What no cost of the month answers for is
    named in the review notes and stays there. A run approved before 0.8.0 keeps its figures; *Allocation Runs Over
    Several Months* lists those that may differ, for an accountant to reverse and make again where it matters.
19. A supplier invoice belongs to the month it is posted in. One the supplier dated in an earlier month is named in
    the review notes. Nothing settles it with that month's loading: such a path would need the invoice, the month,
    the amount and an approver, and a guard against using it twice.
20. While a run is applied its reading of the stock entries stands. When the cycle's last run that read an entry is
    reversed, that reading is still used, and the review notes compare it with today's workstations: department,
    rate, components, and the effect on the figures. *Read Loading Again With Today's Workstations* uses today's
    instead. An entry with another amount is read as it is today. A reversed run kept no reading before 0.7.1, or
    before 0.8.0 when it held nothing: the notes say that the old state cannot be proven.
21. One beneficiary on a line does not say who bought the item. *Divide Each Item Among Customers By* does (0.9.0):
    the item keeps its share, and the same amount is divided by what each customer bought of it in the run's period,
    by quantity in the stock unit or by net amount, less what came back. The lines then have both. They take the
    place of the line without a customer and are never added to it, so by item, by customer and by center the profit
    is the same. An item nobody bought, net, keeps its share without a customer, and one who returned more than was
    bought takes none; the review notes name both. A later step cannot take the cost on from such an item: it would
    lose whose part it moves. The weights are part of what is approved: a sale posted after the preview stops the
    approval, as a new reading does. One posted after the approval changes nothing: reverse and run again.
22. To divide a month that was already allocated by item: reverse its run, cancel and amend the cycle with the new
    setting, and run again. *New Revision* is for a policy that changes from a later date.
23. Who bought an item is read from all sales of the company, whatever cost center the cost came from. So local
    freight on an item reaches the export customers of the same item. When the cost belongs to one channel, set
    *Customer Allocation Scope* to *Source Cost Center Sales* (0.10.0): only what was sold on the segment's source, or
    on a center under it, counts. A source that is a group is one channel; for each center apart, use a segment each.
    - The center is that of the sales invoice's row, never of its head or of the expense. A return counts where its
      original row was sold, whatever center the credit note names; one without an original row, on its own center.
    - An item with a sale whose row has no cost center of the company keeps its whole share without a customer: any
      division would be a guess. Items whose rows are all known do not wait for it.
    - A source with no sales gives no customer. It never falls back to the whole company. Bring its cost to the
      channel's center in an earlier segment, then divide from there.
    - The preview names the scope, the basis, what other centers sold and was not counted, and each invoice it could
      not place. All of it is part of what is approved.
    - Blank and *All Company Sales* are the same, and give the figures and the fingerprint of 0.9.0. An applied run is
      never changed: use *New Revision* from a later date, or rule 22 for a month already applied.
    The setting says who the cost is for only if the cost center of the sales row does mean the channel on this site.
24. A run reads the ledger as ERPNext's statements do by default: entries of no finance book and of the company's
    default one. *Cost After Allocation* can show another book; a run that allocated entries the choice leaves out is
    then left out as a whole and named, for its shares do not say which entry they came from.

25. Loading that an approved *Loading Evidence* proves is held on the account the evidence names, before the rest of its
    component is shared by cost (0.12.0), whatever component the account has now. Evidence of more than the account
    cost in its department and month is named in the review notes: as much other cost of the department waits, and it
    answers for no loading, so a bill that comes later still meets it. An account no step of the cycle takes keeps its
    loading: nothing of another account is held for it. The run records the account beside the loading it met. A run
    approved before kept only the component: what may still be open of one account is what is left had the run met all
    of it, and the remainder is shared by cost as before.

26. A month is proven whole for a department when the run's period has all of its days, every operating cost put on
    goods in it is marked by ERPNext with a known department and component or proven by *Loading Evidence*, and no
    mark is a corrective cost without its operation (0.12.0). What is left of a loaded cost is then on no goods: idle
    hours, a rate below the cost. It is an expense of the month, and a cycle that takes the account gives it to the
    products. One entry nobody proved holds the rest again, for all departments; loading of an unknown component,
    for its department. A part of a month always waits, since its other days may load more.
    - Never more than the cost less all that goods carry: where goods carry more of one account or component than the
      ledger has, the rest of the department's other loaded cost waits for as much, and the notes say so.
    - To keep idle cost off the products, leave the account out of the cycle, or give it to a cost center.
    - Prove and close production before the run. Goods made after it take cost the run already gave away. Starting the
      period again names those entries; reverse the run and run the period again.
    - Applied runs change nothing, and what a run of an earlier version held stays held until it is reversed. A preview
      with other figures now is refused at approval, as after any other change, until it is refreshed.
27. By the lines of a *Financial Statement Template*, the *Advanced Profitability Statement* puts plan, actual and last
    year on the lines the plan was published with (*Classification* = *As Published*, 0.12.0). They come from
    `financial_budget.api.classification_v1.read_classification`, looked up at run time; the fields of `epm.v1` are the
    same. An account or a cost center made after the plan was approved has no line in it, and is named. *Current* puts
    both on today's mapping and names each amount of the plan that is on another line than when it was published.
    - Rows are put on lines in memory. No document, share or ledger entry is changed.
    - A release from before Financial Budget 0.10.0 has nothing to read them from. Its plan stays as it was read until
      now and the actual on today's lines, and the message says *Legacy Unverified*.
    - The same holds, with the reason, for an older Financial Budget, for a user who may not read the whole plan and
      for another *Template* than the published one.
    - *Profitability Lines* and `read_actual` do not use it.

A user who cannot read the whole ledger of the company cannot run an allocation. Dividing among customers also needs
every sales invoice of the period.

A user limited to some customers, by a User Permission on Customer, Customer Group or Territory, sees only their line
items and their documents, and the reports say that the result is not the whole company. The same holds for a user limited
to some items, by Item, Item Group or Brand (0.13.0). A run, a cycle or a sheet that names another customer or item is one
document: such a user sees neither it nor the rows of its tables. The rule is in `controlling/permissions.py`, and
lists, exports, files and the API follow it (0.10.1).

A limit on what the figures do not name cannot be applied to them, so the report is refused and says why (0.13.0):

| The user is limited by | *Cost After Allocation*, *Cost Center and Statement Coverage*, *Cost Classification*, *Department Capacity* | *Sales Profitability*, *Advanced Profitability Statement*, the other views of *Production Cost* |
|---|---|---|
| Customer, Customer Group, Territory | Without the documents of other customers | Their part |
| Item, Item Group, Brand, Sales Channel | Refused | Their part |
| Sales Person, Supplier or another party but an employee | Refused | Refused |

This covers this app only:
- ERPNext's own GL Entry list and General Ledger show a role that reads them every party, whatever its customers are.
- What was moved off a cost center is still shown there, without who received it. Its total can be guessed from that.
- A limited user is given no result of this app's reports that was prepared for another user, or for them before they were
  limited, also by its name and with the role *Prepared Report User*. Reports of other apps are as Frappe has them.
- On Frappe 15.69.0 the rows of the tables of ERPNext's own documents can be asked for without the document, and Frappe
  does not look at the User Permissions of the person then. That needs a newer Frappe.

Not in 0.2.0: filtering a source by item, rate times quantity, meter differences, reciprocal allocation,
allocation of plans, and journal entries from a run.

## How a cost is classified

Three things are said of a cost: its *Profitability Component*, its *Cost Behavior*, and as what it goes on goods. Until
0.13.0 each account said them, for all its cost centers and for ever. A company may now decide them by cost center and
month. Nothing changes for a company that does not (*Cost Classification* = Legacy).

1. A rule is a row on an account: for one cost center, a group of them or all, from the first day of a month to the
   last day of another. It says any of the three, or *Never on Goods*, or a code and a label of the finance team's own.
   What it leaves blank it does not say.
2. For each of the three by itself the search starts on the account of the ledger line: the rule of the line's cost
   center, of the nearest group around it, of every cost center, then the account's own value. Then the same on the
   account above, and so on. A general value of the account is before a rule of its parent for this very cost center.
   *Never on Goods* ends the search of what goes on goods, not the others.
3. The cost center is the one the cost was posted on. What a run moves stays what it was where it came from.
4. Two rules of one place and one month that say different things have no order: the version cannot be approved. The same
   rule twice counts once and is named; a new one is refused.
5. The rows on the accounts are in preparation. A *Controlling Classification Version* copies all of them, with the
   accounts' own values, and shows what is new and what is gone. Another person approves it, under the lock of the
   company and only if nothing changed since. The last one approved is in force; a draft changes nothing. Whoever may
   prepare a version may change the rules from there, without the right to change the chart of accounts. While a company
   is Active, a change of an account's own value waits for a version too.
6. *Compare* changes no result. Open *Cost Classification* to see each cost by the rules beside what it is now, with the
   rule that counts, those it hides, and the statement line of Financial Budget when that is installed. The statement
   line comes from the *Financial Statement Mapping* alone and never from these rules.
7. An applied run keeps what it read. Its accounts and cost centers stay so in its months, in every report, until it is
   reversed. A run made before 0.13.0 keeps the account's own values. A run over several months whose classification
   changes inside them is blocked: its lines are dated at the end.
8. ERPNext copies a new account of a parent company to its children with all its rows. The rules are left out of the
   copy: they name cost centers of one company.

## How the sheet of a month works

1. What may be shared of a source is not calculated by the sheet. A trial of the run says it, so whatever the run leaves
   out is left out here too, and the *Reconciliation* tab names each part.
2. The shares are divided in the order the run divides them: channel, beneficiary, then customer. Preview compares the
   two amount by amount and refuses a difference.
3. One basis and one unit for each source. A part of a source, such as one of two channels, is a percentage of what the
   earlier steps left, and its cycle holds for that month only. A whole source gives a cycle the next month uses again.
4. A center that ERPNext divided has nothing left. The sheet then compares what each center got with what the file
   proves, and moves the difference from those that got too much.
5. Approval submits the reading and the cycle with the approver's own rights, all or nothing. Cancelling the sheet
   cancels its own reading; a cycle or a rule others may use stays.
6. The vouchers are kept as text: the sheet never keeps a document from being cancelled.
7. The approval keeps the key and the values of every entry of its sources: those on the center, and those a *Cost Center
   Allocation* of it put on others. *Reconcile Ledger* reads the same sources again, in the finance book of the approval,
   and compares the two sets of keys, then the values. What is left of an entry is not compared, since the sheet's own run
   changes it. An entry that is gone was cancelled, or moved out of the sources, or cannot be told. What reads the same
   entries differently, such as a setting of the account, a link to a sale or a *Loading Evidence*, is listed apart.
8. What is left of a source is one of three things, each in its own column. *Left on the Source* is free and only not
   allocated yet: any cycle may take it. *Held* waits until it is known what goods carry of it. *Retained on Purpose* is
   a row of *Cost Retained on Purpose*: an amount of one account and cost center, with its reason, on a sheet of one month.
9. A row is in force from the approval of its sheet, by another person where the company wants that, with shares beside it
   or with none. It comes off the cost once, before weights and percentages are worked out, after what goods carry and
   what waits. Every run leaves it, the sheet's own, the same cycle's again and any other's, and the *Temporary
   Allocation* of Financial Budget cannot start to split it. More than is free is refused. If the cost falls later, or
   goods take it, the run says how much of the decision has no cost any more and gives nothing back.
10. It moves nothing and posts nothing: the cost stays on its center in every profit, and the reports name the decision.
    `read_actual` lists the decisions of the period in `retained`, a key at the end of the head. It is no issue there.
11. *Release Retained Cost* ends one row, with a reason; the shares, the run and the other rows stay. While the shares are
    approved and not applied the sheet is cancelled instead, for they were divided beside that row. Cancelling the sheet,
    once its run is reversed, ends all its rows.

## How a month of production is settled

A *Production Cost Settlement* of a company and a month answers one question for every receipt of finished goods: how much
of the actual cost belongs to it, and how much of that did it already get. The difference then goes where the goods went.

1. **Closed until opened.** Without an approved *Production Settlement Policy* of the company nothing is worked out, and a
   policy opens posting for items without batches and for batches that share one value separately. What is closed can be
   previewed. Another person than its author approves a policy.
2. **The cost of a month** is read entry by entry, by account and cost center, from entries of no finance book and of the
   default one. An entry whose center or amount is not proven stops it. What somebody keeps as cost of the period, with a
   reason, stays there. The rest belongs to what was made in the month. A cost that goods carry and that has no entry at all
   stops it too: it is not a cost of nothing, somebody has not booked it, or booked it on another account or center. A bill
   and its credit note come to nothing and are entries. One entry does not prove that the month is complete: compare
   *Ledger Entries* and *Actual Cost* with the ledger before the approval.
3. **What goods already carry** comes from the additional cost of *Manufacture* entries, row by row, and only where an
   approved *Loading Evidence* says in full which cost it is. It is checked against the ledger and the stock ledger. No
   evidence, or evidence that adds up to another amount, stops the settlement; it is never taken as nothing.
4. **The share of a receipt** is by quantity, by a weight or an amount entered for each receipt, or by a key figure of
   items. The difference of a receipt is its share less what it carries. It is never the net difference divided again: two
   receipts whose differences cancel out still move the value of the stock if only one of them was sold.
   A cost with *Only Goods of* belongs to the goods of that group and the groups under it, in the template and in the
   calculation. Every row of *Weights and Amounts* gives one receipt of one cost its value, or stops the settlement with its
   number: another cost, another basis, the same receipt twice, a receipt that fits twice or belongs to other goods. A
   receipt that already carries some of the cost needs a row, 0 included. One that carries nothing may be left out, and is
   named under *Notes*. A file is read before the table is touched: numbers are cells of Excel, or digits with a point
   before the decimals and nothing between the thousands. In the table of the page a weight is typed or pasted in the
   number format of the site; one the page would read otherwise than it is written, 0,5 for 5, is refused before it becomes
   a number. Another program sends the server a number of its own: read the shares of the receipts before the review.
5. **The way of the goods.** The differences run beside the stock ledger in its own order, with the moving average ERPNext
   used: a sale takes the part of what it took, a transfer carries it to the other warehouse, a linked return brings back
   what its sale took. A way that cannot be told stops the settlement: goods used up or scrapped, a return without its sale,
   stock below nothing, FIFO, batches with a value of their own, serial numbers, goods that left at no value.
6. **What is posted.** One *Stock Reconciliation* for up to 100 items and warehouses, at the closing time, with the same
   quantity and batches and the new rate, against the account of the policy. ERPNext writes the entries. The part of the
   goods sold stays in the expense, where the profit has it; a *Journal Entry* moves it only if the policy says so. No
   amount is rounded away: a rate that does not give the exact value closes posting.
7. **Who.** Whoever saved it before the approval neither approves nor reverses it. Approving also needs ERPNext's right to
   submit the documents it posts, reversing the right to cancel them, in the web page and in the worker. A user limited to
   some items, customers or warehouses is refused.
8. **Nothing changed meanwhile.** *Send for Review* keeps what the figures rest on. The approval, and again the worker before
   each document, locks the company, the settlement, the entries of its costs and the stock ledger of its goods, works all of
   it out again and refuses a difference. Every document is one transaction with its name on the settlement, so a lost answer
   or a stopped worker never posts it twice.
   A sale or a stock entry that began before the goods got another value, or lost it by a reversal, and is stored after
   that is refused as a whole and can be submitted again: ERPNext 15.62.0 would let the goods leave at the value from
   before.
   A month is closed at its closing time, in an open period, when no *Repost Item Valuation* is waiting, also when all was
   sold or nothing differs and no document is needed. The worker asks again before it completes such a settlement, and
   *Confirm Review* asks as well.
9. **One owner of a cost.** The key of every cost and stock is unique while a settlement holds it. Allocations, links to
   sales, retained cost and *Temporary Allocation* are refused on it, and stop it where they came first. Nothing is
   cancelled for the user: the message names the document and what to do. The cost of the period is free for an allocation
   after *Release Cost of the Period*.
10. **Afterwards.** *Compare With the Books* reads the ledger and the stock again. A late entry, or a later movement dated in
    the month, puts the settlement on *Needs Review*; it is never settled again by itself. The two documents of ERPNext
    cannot be cancelled by themselves. *Reverse* asks first what became of the goods whose value a posted *Stock
    Reconciliation* changed, and only of those: goods whose own document was refused have not to be asked about. It cancels
    the documents, the last one first, waits for ERPNext's *Repost Item
    Valuation*, compares quantity, value and every batch with those the approval kept, asks that the cancelled documents
    leave nothing in either ledger, and only then frees the cost. What differs, or was not kept, is *Reversal Failed*:
    *Continue* compares again and cancels nothing twice. It is refused once goods left at the new
    value, and in a closed period. What was reversed is settled again by a new document or by *Amend*, which reads the books
    and the policy in force again and needs another approval, by someone who did not prepare it.
11. **In the reports** the cost of goods sold of ERPNext stays as it is. The settled difference stands beside it with the
    event `COGS_SETTLEMENT`, and is taken off the cost of the period it came from. In a later month the goods leave at the new
    value, and that part is shown as a component of its own. *Settled Production Cost* takes the cost of ERPNext from the
    stock ledger of each sale, less what its returns up to the closing brought back.
    It adds the two only while the books are those of the approval (0.14.2). It compares every entry with the ones the
    approval kept, and what the settlement's own documents do to the stock with what was approved: an entry that came, was
    cancelled or has another value, in the month or in an earlier one, takes every figure of that settlement out of both
    views and out of their files. A line with the document and the reason stands there, and no total. The status does not
    tell: goods that come back to a warehouse the settlement never saw leave it as *Completed*.
    **To a new figure** after a late return: cancel the return, *Reverse* the settlement, enter the return again, and settle
    and approve anew. Taken back while the return stands, the stock is not what it was before the settlement, and it ends as
    *Reversal Failed* until the return is cancelled and *Continue* is pressed. A return dated in the next open month needs
    none of this.

**Settlements approved with 0.14.0.** They are not worked out again and not rewritten. `docs/tools/settlements_to_check.py`
lists, without writing anything, those a finding of 0.14.1 may concern: a cost that was loaded and had no entry, rows of
weights that were not used, a month closed before its time, a sale whose cost in the report was too high. Whether one of
them is reversed is decided by finance, after a look at what moved since. An open one is saved again as a draft, or stops
at the approval or in the worker with the reason.

What it needs from the site: *Valuation Rate* of *Stock Reconciliation Item* with a precision of 9 (*Customize Form*), a
worker and the scheduler. ERPNext 15.62.0 leaves the company out of the bundle it makes for the batches that are there, so
the settlement makes that bundle too, with the company.

**A file of weights or amounts** takes the place of the table only when it divides every cost it is for. What is wrong with it
is said and the table stays: a row that fits no cost or receipt, a receipt that is left out, amounts that do not come to the
cost, weights of nothing, a heading nobody knows with values under it, and a value that nine decimals do not keep. Weights
count only beside each other, so 14 and 6 stand for 0.0000000014 and 0.0000000006.

This is asked of every cost shared by such values, also of one that is not divided now (0.14.3):

| The cost | Amounts | Weights |
|---|---|---|
| nothing was spent, or all of it is of the period, and no goods carry it | come to zero, or there are none | not asked |
| goods carry it and its entry is missing | a value for each receipt that carries it; the sum is asked once the entry is there | the same, and not all of them zero |
| nothing of it was loaded, and the policy does not let it onto goods | come to what belongs to goods, or there are none | not all of them zero, or there are none |
| its cost of the month is a credit, or its period cost is wrong | a value for each receipt that carries it | the same, and not all of them zero |

What is in the way for another reason is said on the page and refuses no file: the closing time, frozen books, the missing
entry itself. The settlement cannot be sent for review before all of it is put right.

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

## How an order's cost is explained

1. Materials and goods come from the stock ledger as it is now, after any repost. Hours come from submitted job
   cards at the rate the order charged. Operating cost on the goods comes from the marks ERPNext left on each
   stock entry: the operation, or only the order.
2. An entry from an older version has no marks, nor has any of ERPNext v15.62.0. Its additional cost is shown apart
   and sent for review; nothing is concluded from its description, and no old document is rewritten.
3. Every order is followed from its start until *To Date*. While it is open, materials not used up and operations
   not loaded are cost in process. Differences appear only when it is finished, closed or stopped.
4. The standard is the order's own copy of its bill of materials for the good quantity, with the normal loss
   allowed, and the Activity Price on the day the order was planned for. Without a price, hours are compared and
   the rate is not. Hours allowed follow the good quantity, setup time included.
5. Price difference is the quantity used by the difference in price; usage is the quantity difference by the
   standard price. Replaced materials, missing prices, rework, scrap and other costs stay under *Not Compared*.
6. Capacity compares the price with the ledger: fixed cost not covered is the spending difference plus the unused
   capacity. The goods already carry these costs through the rate, so nothing here is taken from profit again.
7. A user who cannot see every cost center and warehouse of the company is refused: part of a cost misleads.

The report needs an accounting role, not a right on work orders. A company without production has empty views and
nothing to set up.

8. *Cost After Allocation* moves the credit of the loaded cost from the center of the goods to the department of each
   operation, by the same marks, or to the department an approved *Loading Evidence* names. Allocation runs still take a
   department's whole cost: the credit is not in their pool.

Not in 0.6.0: the hour-rate split as it was on the day of the order (ERPNext keeps only today's), and loading
by account rather than by component.
Not in 0.5.0: posting the loaded cost to an account for each department, correcting valuation, equivalent units
for long processes, joint products, subcontracting, and filling prices from a plan.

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

`CC_DISABLED`, `GL_SPLIT_CONFIRMED` and `RUN_CONSUMED` say what is known of an amount. No measure fails for them and no
run holds an amount because of them. ERPNext keeps no date of disabling a cost center, so a line on one may be older
than the disabling: `CC_DISABLED` is there to be looked at, and does not claim the line was wrong when it was posted.

## Which cost has a beneficiary

The summary of *Cost Center and Statement Coverage* also says how much of Profit and Loss has a known item, a known
customer, or both, by the rules of *Sales Profitability* and after the runs in effect. The percentage is of absolute
amounts, and by amount only: a run's share is of no single ledger line. What a run gave a center and then took from it
counts once, where it ended. An account and cost centers may be chosen. With a filter that leaves out part of a
voucher or of what a run moved (voucher, finance book, closing entries, project, document currency) it is *Not
available*. Cost without a beneficiary is not an error: unused capacity, say, belongs to no product.
