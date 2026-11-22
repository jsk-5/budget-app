import csv
import io
from pathlib import Path
import tempfile
import unittest

from app import Store, HEADERS, money, parse_csv


def csv_text(*rows):
    output = io.StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow(HEADERS)
    writer.writerows(rows)
    return output.getvalue()


def purchase(date='10/11/2026', amount='5.00', memo='CAFE     Cafe, London', account='****1234'):
    return [date, account, amount, 'Purchase', memo]


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / 'budget.sqlite3'
        self.store = Store(self.path)

    def tearDown(self):
        self.directory.cleanup()

    def genre(self, name='Food', limit='100', month='2026-11', excluded=False):
        return self.store.save_genre(dict(name=name, limit=limit, month=month, excluded=excluded))['id']

    def test_same_file_and_overlapping_imports_preserve_identical_purchases(self):
        a = purchase()
        first = csv_text(a, a, purchase('11/11/2026'))
        self.assertEqual(self.store.commit_import(first, 'first.csv')['added'], 3)
        self.assertEqual(self.store.commit_import(first, 'again.csv')['added'], 0)
        overlap = csv_text(a, a, a, purchase('11/11/2026'), purchase('12/11/2026'))
        preview = self.store.preview(overlap)
        self.assertEqual((preview['added'], preview['duplicates']), (2, 3))
        result = self.store.commit_import(overlap, 'overlap.csv')
        self.assertEqual(result['added'], 2)
        self.assertEqual(len(self.store.state('2026-11')['transactions']), 5)

    def test_tags_survive_duplicates_and_restart(self):
        source = csv_text(purchase())
        self.store.commit_import(source, 'first.csv')
        genre = self.genre()
        transaction = self.store.state('2026-11')['transactions'][0]
        self.store.tag(transaction['id'], genre)
        restarted = Store(self.path)
        restarted.commit_import(source, 'again.csv')
        self.assertEqual(restarted.state('2026-11')['transactions'][0]['genre_id'], genre)

    def test_merchant_memory_only_affects_future_imports(self):
        self.store.commit_import(csv_text(purchase(),purchase('11/11/2026')), 'first.csv')
        state = self.store.state('2026-11')
        food = self.genre()
        self.store.tag(state['transactions'][0]['id'], food)
        self.store.commit_import(csv_text(purchase('12/11/2026')), 'new.csv')
        transactions = self.store.state('2026-11')['transactions']
        self.assertEqual([r['genre_id'] for r in transactions], [food,food,None])
        self.store.tag(transactions[0]['id'], None)
        self.store.commit_import(csv_text(purchase('13/11/2026')), 'last.csv')
        self.assertIsNone(self.store.state('2026-11')['transactions'][0]['genre_id'])

    def test_merchant_memory_does_not_guess_similar_merchants(self):
        self.store.commit_import(csv_text(purchase()), 'first.csv')
        food = self.genre()
        self.store.tag(self.store.state('2026-11')['transactions'][0]['id'], food)
        self.store.commit_import(csv_text(purchase('11/11/2026', memo='CAFE B     Cafe B, London')), 'next.csv')
        self.assertIsNone(self.store.state('2026-11')['transactions'][0]['genre_id'])

    def test_repayments_excluded_and_refunds_reduce_their_month(self):
        repayment = ['12/11/2026', '****1234', '-100.00', 'Payment received', 'PAYMENT BY DIRECT DEBIT\tPayment By Direct De']
        self.store.commit_import(csv_text(purchase(amount='100.00'), purchase('11/11/2026','-20.00'), repayment,
                                          purchase('01/12/2026','-10.00')), 'first.csv')
        food = self.genre()
        november = self.store.state('2026-11')['transactions']
        for t in november:
            if t['subcategory'] == 'Purchase':
                self.store.tag(t['id'], food)
        november = self.store.state('2026-11')['transactions']
        self.assertEqual(sum(t['amount'] for t in november if not t['excluded']), 8000)
        pay = next(t for t in november if t['subcategory']=='Payment received')
        self.assertEqual(pay['excluded'], 1)
        self.assertEqual(sum(t['amount'] for t in self.store.state('2026-12')['transactions']), -1000)

    def test_limit_history_carries_forward_and_changes_selected_month_onward(self):
        food = self.genre(month='2026-10')
        self.assertEqual(next(g for g in self.store.state('2026-11')['genres'] if g['id']==food)['spending_limit'],10000)
        self.store.save_genre(dict(id=food,name='Food',month='2026-12',limit='200',excluded=False))
        self.assertEqual(next(g for g in self.store.state('2026-11')['genres'] if g['id']==food)['spending_limit'],10000)
        self.assertEqual(next(g for g in self.store.state('2027-01')['genres'] if g['id']==food)['spending_limit'],20000)
        self.store.save_genre(dict(id=food,name='Food',month='2026-11',limit='150',excluded=False))
        for month,limit in [('2026-10',10000),('2026-11',15000),('2026-12',15000)]:
            self.assertEqual(next(g for g in self.store.state(month)['genres'] if g['id']==food)['spending_limit'],limit)
        self.store.save_genre(dict(id=food,name='Food',month='2026-12',limit='',excluded=False))
        self.assertIsNone(next(g for g in self.store.state('2027-01')['genres'] if g['id']==food)['spending_limit'])

    def test_rename_does_not_reset_limit_history(self):
        food = self.genre()
        self.store.save_genre(dict(id=food,name='Eating out',month='2026-11',limit='',excluded=False,update_limit=False))
        renamed = next(g for g in self.store.state('2026-11')['genres'] if g['id']==food)
        self.assertEqual((renamed['name'],renamed['spending_limit']),('Eating out',10000))

    def test_invalid_rows_block_entire_import(self):
        text = csv_text(purchase(),purchase('31/11/2026'),purchase(amount='abc'))
        self.assertEqual(len(self.store.preview(text)['errors']),2)
        with self.assertRaises(ValueError): self.store.commit_import(text,'invalid.csv')
        self.assertEqual(self.store.state('2026-11')['total_transactions'],0)

    def test_correct_amounts_and_csv_quoting(self):
        rows,errors = parse_csv(csv_text(purchase(amount='1,234.56',memo='SHOP     Shop, "London"\nDetails')))
        self.assertEqual(errors,[])
        self.assertEqual(rows[0]['amount'],123456)
        self.assertEqual(money('0.01'),1)
        self.assertEqual(money('-0.01'),-1)
        for bad in ['NaN','1.234','1,2','Infinity','']:
            with self.assertRaises(ValueError): money(bad)

    def test_whitespace_changes_match_but_different_accounts_do_not(self):
        self.store.commit_import(csv_text(purchase()),'first.csv')
        self.assertEqual(self.store.preview(csv_text(purchase(memo='CAFE\t Cafe, London  ')))['duplicates'],1)
        self.assertEqual(self.store.preview(csv_text(purchase(account='****5678')))['added'],1)

    def test_preview_never_saves(self):
        self.store.preview(csv_text(purchase()))
        self.assertEqual(self.store.state('2026-11')['total_transactions'],0)

    def test_empty_or_wrong_csv_rejected(self):
        for source in ['', 'Date,Amount\n10/11/2026,5',csv_text()]:
            with self.assertRaises(ValueError): self.store.preview(source)


if __name__ == '__main__':
    unittest.main()
