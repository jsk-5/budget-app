# Budget app

A local Python app for importing Barclaycard CSV transactions, tagging them with your own genres, and tracking pay-period spending limits. Uses only Python's standard library.

## Run

Requires Python 3.11 or later:

```sh
python3 app.py
```

Open http://127.0.0.1:8765. Your database stays on your computer and is excluded from Git, along with CSV files and private screenshots.

See [the user guide](outputs/README.md) for importing, tagging, payday settings, genre limits and backups.

## Verify

```sh
python3 -m unittest discover -s tests -v
```
