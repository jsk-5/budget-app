import csv
import datetime as dt
import io
from pathlib import Path
import tempfile
import unittest

from app import Store, HEADERS, money, parse_csv, period_bounds, period_month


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

    def manual(self, **changes):
        import secrets
        return dict(date='2026-11-25', merchant='CAFE', amount='12.50',
                    kind='purchase', request_id=secrets.token_hex(16)) | changes

    def test_manual_purchases_refunds_memory_and_pay_period(self):
        self.store.save_settings({'payday':25})
        genre = self.genre()
        result = self.store.add_manual(self.manual(genre_id=genre))
        self.store.add_manual(self.manual(kind='refund', amount='2.50'))
        state = Store(self.path).state('2026-11')
        self.assertEqual(result['period'], '2026-11')
        self.assertEqual(sum(t['amount'] for t in state['transactions']), 1000)
        self.assertTrue(all(t['genre_id']==genre and t['source']=='manual' for t in state['transactions']))
        self.assertEqual(self.store.state('2026-10')['transactions'], [])
        self.assertEqual(self.store.preview(csv_text(purchase()))['rows'][0]['genre_id'], genre)

    def test_manual_retry_does_not_duplicate_but_distinct_entries_do(self):
        entry = self.manual()
        first = self.store.add_manual(entry)
        self.assertEqual(self.store.add_manual(entry), first)
        self.store.add_manual(self.manual())
        self.assertEqual(self.store.state('2026-11')['total_transactions'], 2)
        source = csv_text(purchase('25/11/2026', '12.50', 'CAFE'))
        self.assertEqual(self.store.commit_import(source, 'test.csv')['added'], 1)
        self.assertEqual(self.store.commit_import(source, 'test.csv')['added'], 0)
        self.store.delete_manual(first['id'])
        rows = self.store.state('2026-11')['transactions']
        self.assertEqual(len(rows), 2)
        with self.assertRaises(ValueError):
            self.store.delete_manual(next(t['id'] for t in rows if t['source']=='csv'))

    def test_invalid_manual_entries_do_not_save(self):
        for changes in ({'date':'2026-02-30'}, {'date':'20261125'}, {'merchant':' '},
                        {'amount':'0'}, {'amount':'-1'}, {'amount':'1.234'},
                        {'kind':'unknown'}, {'genre_id':999}, {'genre_id':True}, {'request_id':''}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.store.add_manual(self.manual(**changes))
        self.assertEqual(self.store.state('2026-11')['total_transactions'], 0)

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

    def test_payday_setting_persists_and_validates_without_changing_data(self):
        self.assertEqual(self.store.state('2026-11')['payday'],1)
        self.store.save_settings({'payday':25})
        self.assertEqual(Store(self.path).state('2026-11')['payday'],25)
        for invalid in [0,32,-1,1.5,'25',None,True]:
            with self.assertRaises(ValueError): self.store.save_settings({'payday':invalid})
        self.assertEqual(self.store.state('2026-11')['payday'],25)

    def test_period_includes_payday_and_excludes_next_payday(self):
        self.store.save_settings({'payday':25})
        self.store.commit_import(csv_text(*(purchase(date) for date in
            ['24/11/2026','25/11/2026','24/12/2026','25/12/2026'])),'period.csv')
        period=self.store.state('2026-11')
        self.assertEqual((period['period_start'],period['period_end'],period['next_payday']),
                         ('2026-11-25','2026-12-24','2026-12-25'))
        self.assertEqual({t['date'] for t in period['transactions']},{'2026-11-25','2026-12-24'})
        self.assertEqual([t['date'] for t in self.store.state('2026-12')['transactions']],['2026-12-25'])

    def test_short_months_and_year_rollover(self):
        cases=[('2026-01',31,'2026-01-31','2026-02-28'),
               ('2026-02',31,'2026-02-28','2026-03-31'),
               ('2024-02',31,'2024-02-29','2024-03-31'),
               ('2026-04',31,'2026-04-30','2026-05-31'),
               ('2026-12',25,'2026-12-25','2027-01-25')]
        for month,payday,start,end in cases:
            with self.subTest(month=month,payday=payday):
                self.assertEqual(tuple(d.isoformat() for d in period_bounds(month,payday)),(start,end))

    def test_periods_partition_dates_without_gaps_or_overlap(self):
        start=dt.date(2023,12,1)
        for payday in [1,25,29,30,31]:
            for offset in range(180):
                date=start+dt.timedelta(days=offset)
                month=period_month(date,payday)
                first,next_payday=period_bounds(month,payday)
                self.assertTrue(first<=date<next_payday)
                self.assertEqual(period_month(first,payday),month)
                self.assertNotEqual(period_month(next_payday,payday),month)

    def test_payday_regroups_transactions_preserving_tags_and_limits(self):
        self.store.commit_import(csv_text(purchase('26/11/2026'),purchase('10/12/2026','-2.00')),'before.csv')
        food=self.genre(limit='20')
        for month in ['2026-11','2026-12']:
            for t in self.store.state(month)['transactions']: self.store.tag(t['id'],food)
        self.store.save_settings({'payday':25})
        state=self.store.state('2026-11')
        self.assertEqual(len(state['transactions']),2)
        self.assertTrue(all(t['genre_id']==food for t in state['transactions']))
        self.assertEqual(sum(t['amount'] for t in state['transactions']),300)
        self.assertEqual(next(g for g in state['genres'] if g['id']==food)['spending_limit'],2000)
        self.assertEqual(self.store.commit_import(csv_text(purchase('26/11/2026')),'again.csv')['added'],0)

    def test_import_periods_use_saved_payday(self):
        self.store.save_settings({'payday':25})
        source=csv_text(purchase('01/11/2026'),purchase('25/11/2026'))
        self.assertEqual(self.store.preview(source)['periods'],['2026-10','2026-11'])
        self.assertEqual(self.store.commit_import(source,'periods.csv')['periods'],['2026-10','2026-11'])

    def test_default_view_uses_current_pay_period(self):
        from unittest.mock import patch
        class FixedDate(dt.date):
            @classmethod
            def today(cls): return cls(2026,1,10)
        self.store.save_settings({'payday':25})
        with patch('app.dt.date',FixedDate):
            state=self.store.state()
        self.assertEqual(state['month'],'2025-12')
        self.assertEqual((state['period_start'],state['period_end']),('2025-12-25','2026-01-24'))


if __name__ == '__main__':
    unittest.main()
