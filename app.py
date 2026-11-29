#!/usr/bin/env python3
"""A private, local Barclaycard spending tracker. Python standard library only."""
from __future__ import annotations

import argparse
import calendar
import collections
from contextlib import contextmanager
import csv
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import webbrowser

ROOT = Path(__file__).resolve().parent
HEADERS = ['Date', 'Account/Card No', 'Amount', 'Subcategory', 'Memo']
MAX_BODY = 8 * 1024 * 1024


def clean(value):
    return ' '.join(value.split())


def money(value):
    """Parse pounds into integer pennies without rounding bank amounts."""
    value = str(value).strip().replace('£', '')
    if not re.fullmatch(r'-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?', value):
        raise ValueError('Use an amount such as 24.50 or 1,200.00.')
    try:
        pennies = Decimal(value.replace(',', '')) * 100
        if abs(pennies) > 10**12:
            raise ValueError('Amount is too large.')
        return int(pennies)
    except InvalidOperation:
        raise ValueError('Invalid amount.') from None


def valid_month(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}', value):
        raise ValueError('Choose a month.')
    try:
        dt.date.fromisoformat(value + '-01')
    except ValueError:
        raise ValueError('Choose a valid month.') from None
    return value


def shift_month(month, offset):
    year, number = map(int, valid_month(month).split('-'))
    year, index = divmod(year * 12 + number - 1 + offset, 12)
    return valid_month(f'{year:04d}-{index + 1:02d}')


def payday_date(month, payday):
    year, number = map(int, valid_month(month).split('-'))
    return dt.date(year, number, min(payday, calendar.monthrange(year, number)[1]))


def period_month(date, payday):
    month = date.strftime('%Y-%m')
    return shift_month(month, -1) if date < payday_date(month, payday) else month


def period_bounds(month, payday):
    """Start inclusive, next payday exclusive: no double counting at boundaries."""
    return payday_date(month, payday), payday_date(shift_month(month, 1), payday)


def merchant_for(memo):
    # Barclaycard pads the merchant name before its expanded location/reference.
    # Conservative matching: never guess using partial or fuzzy merchant names.
    name = clean(re.split(r'\t| {2,}', memo.strip(), maxsplit=1)[0])
    return name or clean(memo)


def parse_csv(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Choose a non-empty Barclaycard CSV file.')
    reader = csv.reader(io.StringIO(text.lstrip('\ufeff'), newline=''), strict=True)
    try:
        headers = [h.strip() for h in next(reader)]
    except (StopIteration, csv.Error):
        raise ValueError('The CSV header could not be read.') from None
    if len(headers) != len(set(headers)) or set(headers) != set(HEADERS):
        raise ValueError('Expected Barclaycard columns: ' + ', '.join(HEADERS))
    rows, errors = [], []
    try:
        for values in reader:
            line = reader.line_num
            if not values or not any(v.strip() for v in values):
                continue
            if len(values) != len(headers):
                errors.append({'line': line, 'message': 'Wrong number of columns.'})
                continue
            r = dict(zip(headers, values))
            try:
                if not re.fullmatch(r'\d{2}/\d{2}/\d{4}', r['Date'].strip()):
                    raise ValueError('Date must use DD/MM/YYYY.')
                date = dt.datetime.strptime(r['Date'].strip(), '%d/%m/%Y').date().isoformat()
                amount = money(r['Amount'])
                account, subtype, memo = (clean(r[k]) for k in ('Account/Card No', 'Subcategory', 'Memo'))
                if not account or not subtype or not memo:
                    raise ValueError('Account, subcategory and memo must not be empty.')
                merchant = merchant_for(r['Memo'])
                canonical = json.dumps([account, date, amount, subtype, memo], ensure_ascii=False)
                fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
                rows.append(dict(line=line, date=date, account=account, amount=amount,
                                 subcategory=subtype, memo=memo, merchant=merchant,
                                 merchant_key=merchant.casefold(), fingerprint=fingerprint))
            except ValueError as e:
                errors.append({'line': line, 'message': str(e)})
    except csv.Error as e:
        errors.append({'line': reader.line_num, 'message': 'Malformed CSV: ' + str(e)})
    if not rows and not errors:
        raise ValueError('This CSV contains no transactions.')
    return rows, errors


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS genres (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    excluded INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS limits (
                    genre_id INTEGER NOT NULL REFERENCES genres(id), month TEXT NOT NULL,
                    pennies INTEGER, PRIMARY KEY(genre_id, month));
                CREATE TABLE IF NOT EXISTS merchant_genres (
                    merchant_key TEXT PRIMARY KEY, genre_id INTEGER REFERENCES genres(id));
                CREATE TABLE IF NOT EXISTS imports (
                    id INTEGER PRIMARY KEY, filename TEXT NOT NULL, imported_at TEXT NOT NULL,
                    added INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY, date TEXT NOT NULL, account TEXT NOT NULL,
                    amount INTEGER NOT NULL, subcategory TEXT NOT NULL, memo TEXT NOT NULL,
                    merchant TEXT NOT NULL, merchant_key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, occurrence INTEGER NOT NULL,
                    genre_id INTEGER REFERENCES genres(id),
                    import_id INTEGER NOT NULL REFERENCES imports(id),
                    UNIQUE(fingerprint, occurrence));
                CREATE INDEX IF NOT EXISTS transactions_date ON transactions(date);
            ''')
            if 'source' not in {r['name'] for r in db.execute('PRAGMA table_info(transactions)')}:
                db.execute("ALTER TABLE transactions ADD COLUMN source TEXT NOT NULL DEFAULT 'csv'")
            if db.execute("SELECT 1 FROM settings WHERE key='repayment_genre'").fetchone() is None:
                cursor = db.execute("INSERT INTO genres(name,excluded) VALUES('Card repayment',1)")
                db.execute("INSERT INTO settings VALUES('repayment_genre',?)", (str(cursor.lastrowid),))
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def preview(self, text):
        rows, errors = parse_csv(text)
        with self.connect() as db:
            self.classify(db, rows)
        return self.preview_result(rows, errors)

    def classify(self, db, rows):
        existing = dict(db.execute('SELECT fingerprint, MAX(occurrence) FROM transactions GROUP BY fingerprint').fetchall())
        memory = dict(db.execute('SELECT merchant_key,genre_id FROM merchant_genres').fetchall())
        genres = {r['id']: r['name'] for r in db.execute('SELECT * FROM genres')}
        repayment = int(db.execute("SELECT value FROM settings WHERE key='repayment_genre'").fetchone()[0])
        occurrences = collections.Counter()
        payday = self.payday(db)
        for r in rows:
            r['period'] = period_month(dt.date.fromisoformat(r['date']), payday)
            occurrences[r['fingerprint']] += 1
            r['occurrence'] = occurrences[r['fingerprint']]
            r['duplicate'] = r['occurrence'] <= existing.get(r['fingerprint'], 0)
            r['genre_id'] = memory.get(r['merchant_key'])
            if r['subcategory'].casefold() == 'payment received':
                r['genre_id'] = repayment
            r['genre'] = genres.get(r['genre_id'], 'Untagged')

    @staticmethod
    def preview_result(rows, errors):
        return {'rows': rows, 'errors': errors, 'added': sum(not r['duplicate'] for r in rows),
                'duplicates': sum(r['duplicate'] for r in rows),
                'periods': sorted({r['period'] for r in rows}),
                'months': sorted({r['date'][:7] for r in rows})}

    def commit_import(self, text, filename):
        rows, errors = parse_csv(text)
        if errors:
            raise ValueError('Fix the invalid rows before importing. Nothing has been saved.')
        with self.connect() as db:
            # Serialise matching and inserting so simultaneous imports cannot race.
            db.execute('BEGIN IMMEDIATE')
            self.classify(db, rows)
            new = [r for r in rows if not r['duplicate']]
            if new:
                cursor = db.execute('INSERT INTO imports(filename,imported_at,added) VALUES(?,?,?)',
                                    (Path(str(filename)).name[:240], dt.datetime.now(dt.timezone.utc).isoformat(), len(new)))
                for r in new:
                    fields = ['date','account','amount','subcategory','memo','merchant','merchant_key',
                              'fingerprint','occurrence','genre_id']
                    db.execute('INSERT INTO transactions(' + ','.join(fields) + ',import_id) VALUES(' +
                               ','.join('?' for _ in range(11)) + ')', [r[k] for k in fields] + [cursor.lastrowid])
            return self.preview_result(rows, errors)

    def add_manual(self, data):
        date = data.get('date', '')
        if not isinstance(date, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            raise ValueError('Choose a valid date.')
        parsed_date = dt.date.fromisoformat(date)
        merchant = clean(str(data.get('merchant', '')))
        if not merchant or len(merchant) > 120:
            raise ValueError('Enter a merchant of 1–120 characters.')
        amount = money(data.get('amount', ''))
        if amount <= 0:
            raise ValueError('Enter an amount greater than zero.')
        kind = data.get('kind')
        if kind not in ('purchase', 'refund'):
            raise ValueError('Choose purchase or refund.')
        request_id = data.get('request_id', '')
        if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise ValueError('Reopen the transaction form and try again.')
        fingerprint = 'manual:' + request_id
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            period = period_month(parsed_date, self.payday(db))
            period_bounds(period, self.payday(db))
            existing = db.execute('SELECT id,date FROM transactions WHERE fingerprint=?', (fingerprint,)).fetchone()
            if existing:
                return {'id': existing['id'], 'period': period_month(dt.date.fromisoformat(existing['date']), self.payday(db))}
            genre_id = data.get('genre_id')
            if 'genre_id' not in data:
                remembered = db.execute('SELECT genre_id FROM merchant_genres WHERE merchant_key=?', (merchant.casefold(),)).fetchone()
                genre_id = remembered[0] if remembered else None
            if genre_id is not None and (type(genre_id) is not int or not db.execute('SELECT 1 FROM genres WHERE id=?', (genre_id,)).fetchone()):
                raise ValueError('Genre not found.')
            batch = db.execute('INSERT INTO imports(filename,imported_at,added) VALUES(?,?,1)',
                               ('Manual entry', dt.datetime.now(dt.timezone.utc).isoformat())).lastrowid
            transaction_id = db.execute('''INSERT INTO transactions
                (date,account,amount,subcategory,memo,merchant,merchant_key,fingerprint,occurrence,genre_id,import_id,source)
                VALUES(?,?,?,?,?,?,?,?,1,?,?,'manual')''',
                (date, 'Manual', amount if kind == 'purchase' else -amount,
                 'Purchase' if kind == 'purchase' else 'Refund', merchant, merchant,
                 merchant.casefold(), fingerprint, genre_id, batch)).lastrowid
            if 'genre_id' in data:
                db.execute('''INSERT INTO merchant_genres VALUES(?,?) ON CONFLICT(merchant_key)
                           DO UPDATE SET genre_id=excluded.genre_id''', (merchant.casefold(), genre_id))
        return {'id': transaction_id, 'period': period}

    def delete_manual(self, transaction_id):
        with self.connect() as db:
            if type(transaction_id) is not int:
                raise ValueError('Choose a manual transaction.')
            row = db.execute("SELECT import_id FROM transactions WHERE id=? AND source='manual'", (transaction_id,)).fetchone()
            if not row:
                raise ValueError('Manual transaction not found.')
            db.execute('DELETE FROM transactions WHERE id=?', (transaction_id,))
            db.execute('DELETE FROM imports WHERE id=?', (row['import_id'],))
        return {'saved': True}

    @staticmethod
    def payday(db):
        row = db.execute("SELECT value FROM settings WHERE key='payday'").fetchone()
        return int(row[0]) if row else 1

    def save_settings(self, data):
        payday = data.get('payday')
        if type(payday) is not int or not 1 <= payday <= 31:
            raise ValueError('Payday must be a whole day from 1 to 31.')
        with self.connect() as db:
            db.execute("INSERT INTO settings(key,value) VALUES('payday',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(payday),))
        return {'payday': payday}

    def state(self, month=None):
        with self.connect() as db:
            payday = self.payday(db)
            month = valid_month(month) if month is not None else period_month(dt.date.today(), payday)
            start, end = period_bounds(month, payday)
            genres = [dict(r) for r in db.execute('''SELECT g.*,
                (SELECT pennies FROM limits WHERE genre_id=g.id AND month<=? ORDER BY month DESC LIMIT 1) AS spending_limit
                FROM genres g ORDER BY g.excluded, g.name COLLATE NOCASE''', (month,))]
            transactions = [dict(r) for r in db.execute('''SELECT t.*,g.name AS genre,g.excluded
                FROM transactions t LEFT JOIN genres g ON g.id=t.genre_id
                WHERE t.date>=? AND t.date<? ORDER BY t.date DESC,t.id DESC''', (start.isoformat(),end.isoformat()))]
            months = sorted({period_month(dt.date.fromisoformat(r[0]), payday)
                             for r in db.execute('SELECT DISTINCT date FROM transactions')}, reverse=True)
            return {'month': month, 'genres': genres, 'transactions': transactions, 'months': months,
                    'payday': payday, 'period_start': start.isoformat(),
                    'period_end': (end - dt.timedelta(days=1)).isoformat(), 'next_payday': end.isoformat(),
                    'total_transactions': db.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]}

    def save_genre(self, data):
        name = clean(str(data.get('name', '')))
        if not name or len(name) > 60:
            raise ValueError('Give the genre a name of 1–60 characters.')
        if not isinstance(data.get('excluded', False), bool):
            raise ValueError('Invalid exclusion setting.')
        excluded = int(data.get('excluded', False))
        month = valid_month(data.get('month'))
        limit = data.get('limit', '')
        pennies = None if str(limit).strip() == '' else money(limit)
        if pennies is not None and pennies < 0:
            raise ValueError('A spending limit cannot be negative.')
        with self.connect() as db:
            genre_id = data.get('id')
            if genre_id is None:
                genre_id = db.execute('INSERT INTO genres(name,excluded) VALUES(?,?)', (name,excluded)).lastrowid
            else:
                if not db.execute('SELECT id FROM genres WHERE id=?', (genre_id,)).fetchone():
                    raise ValueError('Genre not found.')
                db.execute('UPDATE genres SET name=?,excluded=? WHERE id=?', (name,excluded,genre_id))
            if data.get('update_limit', True):
                db.execute('DELETE FROM limits WHERE genre_id=? AND month>=?', (genre_id,month))
                db.execute('INSERT INTO limits(genre_id,month,pennies) VALUES(?,?,?)', (genre_id,month,pennies))
        return {'id': genre_id}

    def tag(self, transaction_id, genre_id):
        with self.connect() as db:
            r = db.execute('SELECT merchant_key FROM transactions WHERE id=?', (transaction_id,)).fetchone()
            if not r:
                raise ValueError('Transaction not found.')
            if genre_id is not None and not db.execute('SELECT 1 FROM genres WHERE id=?', (genre_id,)).fetchone():
                raise ValueError('Genre not found.')
            db.execute('UPDATE transactions SET genre_id=? WHERE id=?', (genre_id,transaction_id))
            db.execute('''INSERT INTO merchant_genres VALUES(?,?) ON CONFLICT(merchant_key)
                       DO UPDATE SET genre_id=excluded.genre_id''', (r['merchant_key'],genre_id))
        return {'saved': True}


class Handler(BaseHTTPRequestHandler):
    server_version = 'LocalBudget/1.0'

    def log_message(self, format, *args):
        # Keep account data, transaction details and URL parameters out of logs.
        pass

    def send(self, status, body, content_type='application/json; charset=utf-8', attachment=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if attachment:
            self.send_header('Content-Disposition', 'attachment; filename="' + attachment + '"')
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        port = self.server.server_address[1]
        if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'):
            self.send(403, {'error': 'Open this app using its localhost address.'})
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        url = urlsplit(self.path)
        try:
            if url.path == '/api/state':
                month = parse_qs(url.query).get('month', [None])[0]
                self.send(200, self.server.store.state(month) | {'token': self.server.token})
            elif url.path == '/api/backup':
                # sqlite backup produces a consistent snapshot, even during a write.
                target = sqlite3.connect(':memory:')
                with self.server.store.connect() as source:
                    source.backup(target)
                blob = target.serialize()
                target.close()
                self.send(200, blob, 'application/vnd.sqlite3', f'budget-backup-{dt.date.today()}.sqlite3')
            elif url.path in ('/', '/app.js', '/style.css'):
                name = {'/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css'}[url.path]
                kind = {'index.html':'text/html', 'app.js':'text/javascript', 'style.css':'text/css'}[name]
                self.send(200, (ROOT / 'static' / name).read_bytes(), kind + '; charset=utf-8')
            elif url.path == '/favicon.ico':
                self.send(204, b'', 'image/x-icon')
            else:
                self.send(404, {'error':'Not found.'})
        except ValueError as e:
            self.send(400, {'error': str(e)})

    def do_POST(self):
        if not self.allowed():
            return
        if not secrets.compare_digest(self.headers.get('X-App-Token', ''), self.server.token):
            self.send(403, {'error': 'Refresh the page and try again.'})
            return
        if self.headers.get_content_type() != 'application/json':
            self.send(415, {'error': 'Expected JSON.'})
            return
        try:
            length = int(self.headers.get('Content-Length', 0))
            if length <= 0 or length > MAX_BODY:
                raise ValueError('Choose a CSV smaller than 8 MB.')
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError('Invalid request.')
            path = urlsplit(self.path).path
            if path == '/api/preview':
                result = self.server.store.preview(data.get('csv'))
            elif path == '/api/import':
                result = self.server.store.commit_import(data.get('csv'), data.get('filename', 'transactions.csv'))
            elif path == '/api/genre':
                result = self.server.store.save_genre(data)
            elif path == '/api/settings':
                result = self.server.store.save_settings(data)
            elif path == '/api/manual':
                result = self.server.store.add_manual(data)
            elif path == '/api/manual/delete':
                result = self.server.store.delete_manual(data.get('id'))
            elif path == '/api/tag':
                result = self.server.store.tag(data.get('id'), data.get('genre_id'))
            else:
                self.send(404, {'error': 'Not found.'})
                return
            self.send(200, result)
        except sqlite3.IntegrityError:
            self.send(400, {'error': 'A genre with that name already exists.'})
        except (ValueError, TypeError, KeyError) as e:
            self.send(400, {'error': str(e)})
        except sqlite3.Error:
            self.send(500, {'error': 'Could not save to the local database. Please try again.'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--db', type=Path, default=ROOT / 'data' / 'budget.sqlite3')
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    except OSError as e:
        sys.exit(f'Could not start: {e}. Try python3 app.py --port 8766')
    server.store = Store(args.db)
    server.token = secrets.token_urlsafe(32)
    address = f'http://127.0.0.1:{server.server_address[1]}'
    print(f'Your budget app is ready: {address}', flush=True)
    print('Everything is stored locally. Press Ctrl+C to stop.', flush=True)
    if not args.no_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nBudget app stopped.')
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
