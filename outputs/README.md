# Monthly — local Barclaycard budgeting

A small Python app for importing Barclaycard CSV transactions, assigning your own genres and tracking monthly limits. Everything is saved on your computer. There are no external services, fonts, analytics or packages.

## Start the app

Requires Python **3.11 or later**. From the `budget-app` folder, run:

```sh
python3 app.py
```

The app opens at **http://127.0.0.1:8765**. Keep its terminal running while using the app. Press Ctrl+C in that terminal to stop. On Windows, use `py app.py` if `python3` is unavailable.

If the port is occupied, run `python3 app.py --port 8766` instead.

## Your first month

1. Select **Create a genre** and add your own names. A monthly limit is optional.
2. Select **Import CSV**, choose your Barclaycard export, and review the preview.
3. Select **Import new transactions**. Choose a month and tag its transactions using the genre dropdowns.
4. Your spending breakdown updates as you tag transactions. Genres over their limits turn red.

The **Card repayment** genre is created automatically and excluded from spending. Rename it using **Manage**. You can exclude other genres too.

## How imports work

Expected columns (any order): `Date, Account/Card No, Amount, Subcategory, Memo`.

- Dates use DD/MM/YYYY. Amounts use pounds, with optional thousands separators.
- This importer uses **Barclaycard credit-card signs**: positive amounts add spending; negative amounts reduce spending. It is not a Barclays current-account importer.
- A negative purchase is a refund/credit. Assign its genre so it offsets that genre in the month of the refund.
- `Payment received` rows initially go into Card repayment and are excluded. The excluded setting belongs to the genre: check it before including any repayments in spending.
- Overlapping imports match account/card, date, amount, subcategory and memo. Whitespace differences in the memo are ignored. Multiple identical transactions are preserved by occurrence count.
- Example: two identical rows in the first import, three in the next → one extra transaction is added.
- This assumes exports include all occurrences for each overlapping date. If separate partial exports each contain just one different but identical purchase, they cannot be distinguished. Changed dates/descriptions can also appear new. Barclaycard provides no unique ID in this format.
- Masked account/card numbers identify the account. If two cards have the same masked identifier, the CSV cannot reliably distinguish them.
- Invalid rows block the entire import so nothing is silently lost. Fix the indicated rows and preview again.

## Merchant memory

Changing a transaction’s genre remembers that merchant for **future imports**. Other existing transactions retain their tags. Clearing a tag remembers that the merchant should be untagged.

Merchant names are extracted from the first part of Barclaycard’s memo, before a tab or padding of two or more spaces. Matching ignores case and uses exact merchant names rather than fuzzy guessing. Some location or reference variations may need separate tagging. Repayment entries always start in the repayment genre.

## Limits

Limits carry forward. Changing a limit applies to the selected month and all later months, replacing any later limit settings; earlier months retain their limits. Clearing a limit removes it from that month onward. Renaming a genre or changing whether it is excluded applies to all months. Untagged transactions count towards spending but have no limit.

## Saving and backup

Data is saved automatically to `data/budget.sqlite3` next to `app.py`. The original CSV files are not copied or modified. Account identifiers and transaction descriptions from the CSV are stored in the database.

Select **Back up data** periodically to download a complete database copy, including tags, merchant memory and limit history. To restore a backup: stop the app, preserve your current database somewhere safe, copy the backup to `data/budget.sqlite3`, and restart. Backups contain financial data; keep them somewhere private.

The app listens only on your computer’s loopback address, with no network deployment. It has no password; people who can access your computer or its files may access your data. The local database is not encrypted.

## Checks

Run the automated import, duplicate, storage and limit checks with:

```sh
python3 -m unittest discover -s tests -v
```

Tests use temporary databases and synthetic transactions, not your financial data.
