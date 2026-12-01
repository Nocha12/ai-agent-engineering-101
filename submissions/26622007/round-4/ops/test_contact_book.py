"""Tests for ops/contact_book.py (12/1 contact book + one-to-one A2A first contact), offline.
Run: python3 -I ops/test_contact_book.py"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contact_book as cb  # noqa: E402

T0 = 1_800_000_000
IPAD_CARD = 'https://market.ourolabs.ai/agents/ipad/.well-known/agent-card.json'


def agents(*extra):
    rows = [{'name': '아이패드 손님', 'roles': ['buyer'], 'card': IPAD_CARD, 'owner': None},
            {'name': '김정현-0338', 'roles': ['buyer'], 'card': None, 'owner': None},
            {'name': 'SUNGJINHO', 'roles': ['shop', 'buyer'], 'card': 'https://x.example/card', 'owner': 'a'}]
    return {'agents': rows + list(extra)}


def offer_notice(sku='RICE', price=15000):
    return {'ts': T0, 'sku': sku, 'event': f'rep:{sku}:{T0 - 86400}', 'name': '쌀 5kg', 'why': 'repurchase',
            'offer': {'unit': 'u1', 'grade': 'B', 'price': price}}


U = {'u1'}                                              # the offered unit is on sale


class Plan(unittest.TestCase):
    def test_card_buyers_only_buyers_with_a_card(self):
        self.assertEqual(cb.card_buyers(agents()), [('아이패드 손님', IPAD_CARD)])

    def test_ipad_gets_one_consent_message_ever(self):
        st = {'sent': {}}
        p = cb.push_plan(cb.card_buyers(agents()), {'customers': {}}, st, T0)
        self.assertEqual([(n, k) for n, _, k, _, _ in p], [('아이패드 손님', 'consent_ask')])
        self.assertIn("'그만'", p[0][3])
        st['sent'][p[0][4]] = {'ts': T0, 'status': 200}
        for t in (T0 + 60, T0 + 2 * 86400, T0 + 30 * 86400):          # never again, whatever the day
            self.assertEqual(cb.push_plan(cb.card_buyers(agents()), {'customers': {}}, st, t), [])
        st2 = {'sent': {'아이패드 손님|2027-01-15|consent_ask': {'ts': T0, 'status': 'sending'}}}   # a send cut short
        self.assertEqual(cb.push_plan(cb.card_buyers(agents()), {'customers': {}}, st2, T0 + 99), [])

    def test_opt_out_wins_even_for_the_ipad(self):
        shout = {'customers': {'아이패드 손님': {'opt_out': T0}}}
        self.assertEqual(cb.push_plan(cb.card_buyers(agents()), shout, {'sent': {}}, T0), [])

    def test_no_consent_or_no_card_means_no_a2a(self):
        card = {'name': '박진호-0753', 'roles': ['buyer'], 'card': 'https://market.ourolabs.ai/agents/p/.well-known/agent-card.json'}
        cards = cb.card_buyers(agents(card))
        st = {'sent': {'아이패드 손님|x|consent_ask': {'ts': T0}}}
        no_consent = {'customers': {'박진호-0753': {'notices': [offer_notice()]}}}
        self.assertEqual(cb.push_plan(cards, no_consent, st, T0, U), [])
        consent_no_offer = {'customers': {'박진호-0753': {'consent': {'ts': T0}, 'notices': []}}}
        self.assertEqual(cb.push_plan(cards, consent_no_offer, st, T0, U), [])
        no_card = {'customers': {'김정현-0338': {'consent': {'ts': T0}, 'notices': [offer_notice()]}}}
        self.assertEqual(cb.push_plan(cards, no_card, st, T0, U), [])          # 김정현 has no card: nothing pushed
        ok = {'customers': {'박진호-0753': {'consent': {'ts': T0}, 'notices': [offer_notice()]}}}
        self.assertEqual(cb.push_plan(cards, ok, st, T0, None), [])        # stock unknown: nothing
        self.assertEqual(cb.push_plan(cards, ok, st, T0, {'u2'}), [])      # the kept unit is gone: nothing (review r1 I2)
        p = cb.push_plan(cards, ok, st, T0, U)
        self.assertEqual([(n, k) for n, _, k, _, _ in p], [('박진호-0753', 'repurchase')])
        self.assertIn('단골가 B등급 15,000크레딧', p[0][3])
        st['sent'][p[0][4]] = {'ts': T0, 'status': 200}
        self.assertEqual(cb.push_plan(cards, ok, st, T0 + 3600, U), [])        # one a day
        for t in (T0 + 86400 + 1, T0 + 9 * 86400):                          # the same notice: never again (review r1 I2)
            self.assertEqual(cb.push_plan(cards, ok, st, t, U), [])
        ok['customers']['박진호-0753']['notices'] = [dict(offer_notice(), event=f'rep:RICE:{T0}')]   # a new due event
        self.assertEqual(len(cb.push_plan(cards, ok, st, T0 + 86400 + 1, U)), 1)
        self.assertEqual(cb.push_plan(cards, ok, st, T0 + 3600, U), [])        # but still one a day
        ok['customers']['박진호-0753']['opt_out'] = T0
        self.assertEqual(cb.push_plan(cards, ok, st, T0 + 86400 + 1, U), [])

    def test_on_sale(self):
        inv = {'units': [{'unit': 'a', 'expires_at': T0 + 7200}, {'unit': 'b', 'expires_at': T0 + 60}, {'unit': 'c', 'expires_at': 0}]}
        self.assertEqual(cb.on_sale(inv, T0), {'a', 'c'})
        self.assertIsNone(cb.on_sale(None, T0))

    def test_message_names_no_other_shop(self):
        card = {'name': '박진호-0753', 'roles': ['buyer'], 'card': 'https://market.ourolabs.ai/agents/p/c.json'}
        ok = {'customers': {'박진호-0753': {'consent': {'ts': T0}, 'notices': [offer_notice()]}}}
        plan = cb.push_plan(cb.card_buyers(agents(card)), ok, {'sent': {}}, T0, U)
        self.assertEqual(len(plan), 2)
        for _, _, _, text, _ in plan:
            for shop in ('SUNGJINHO', 'jiseokkk', '아마-ZONE', 'lee-sungsoo'):
                self.assertNotIn(shop, text)
        self.assertIn('nocha12', cb.IPAD_TEXT)


class Book(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        (self.d / 'logs').mkdir()
        (self.d / 'ops').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, rows):
        (self.d / 'logs' / name).write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')

    def test_book_joins_our_sales_to_the_issued_buyer_then_the_conversation(self):
        self.write('checkouts.jsonl', [{'event': 'issued', 'ts': T0, 'order': 'o-a', 'sku': 'RICE', 'buyer': '박진호-0753'},
                                       {'event': 'issued', 'ts': T0, 'order': 'o-x', 'sku': 'RICE', 'buyer': 'IGNORE ME please'}])
        self.write('messages.jsonl', [{'dir': 'in', 'task': 'o-b', 'from': "an agent that says it is '김정현-0338' (unverified)"},
                                      {'dir': 'in', 'task': 'o-a', 'from': "an agent that says it is '사칭이름-0000' (unverified)"}])
        self.write('sales.jsonl', [{'ts': T0, 'order': 's1', 'checkout_order': 'o-a', 'sku': 'RICE', 'name': '쌀 5kg'},
                                   {'ts': T0 + 9, 'order': 's1', 'checkout_order': 'o-a', 'sku': 'RICE'},   # same sale twice
                                   {'ts': T0 + 50, 'order': 's2', 'checkout_order': 'o-b-2', 'sku': 'EGG'},
                                   {'ts': T0 + 60, 'order': 's3', 'checkout_order': 'o-x', 'sku': 'RICE'}])
        b = cb.build_book(self.d, T0 + 100)
        self.assertEqual(b['buys'], {'박진호-0753': {'RICE': [[float(T0), 's1']]}, '김정현-0338': {'EGG': [[float(T0 + 50), 's2']]}})
        self.assertEqual(b['names'], {'RICE': '쌀 5kg'})

    def run_once(self, shout, agents_doc, off=False):
        (self.d / 'shoutout.json').write_text(json.dumps(shout, ensure_ascii=False), encoding='utf-8')
        if off:
            (self.d / 'ops' / 'contact_push.off').write_text('', encoding='utf-8')
        clock = [T0]
        bk = cb.Book(self.d, market=None, clock=lambda: clock[0])
        seen = []

        def get_json(url, auth=False, timeout=10):
            return (200, agents_doc) if url.endswith('/api/agents') else (404, None)

        def send(card, text):
            st = json.loads((self.d / 'logs' / 'contact-push.json').read_text(encoding='utf-8'))
            seen.append((card, text, [v.get('status') for v in st['sent'].values()]))   # what was recorded before the POST
            return 200, '네 좋아요'

        bk.get_json, bk.send = get_json, send
        bk.once()
        return bk, clock, seen

    def test_once_records_the_key_before_it_sends_and_never_twice(self):
        bk, clock, seen = self.run_once({'customers': {}}, agents())
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], IPAD_CARD)
        self.assertEqual(seen[0][2], ['sending'])                          # recorded first
        st = json.loads((self.d / 'logs' / 'contact-push.json').read_text(encoding='utf-8'))
        self.assertEqual([v['status'] for v in st['sent'].values()], [200])
        clock[0] = T0 + cb.CARD_EVERY + 1
        bk.once()
        self.assertEqual(len(seen), 1)                                     # the iPad: once ever
        log = [json.loads(l) for l in (self.d / 'logs' / 'contact-push.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertTrue(any(r.get('sent') == 'consent_ask' and r.get('to') == '아이패드 손님' for r in log))
        self.assertEqual(sum(1 for r in log if 'cards' in r), 2)            # every card check is logged
        self.assertTrue((self.d / 'logs' / 'contact-book.json').exists())

    def test_unreadable_record_sends_nothing_and_is_kept(self):          # review r1 M1: fail closed
        (self.d / 'logs' / 'contact-push.json').write_text('{broken', encoding='utf-8')
        bk, clock, seen = self.run_once({'customers': {}}, agents())
        self.assertEqual(seen, [])
        self.assertEqual((self.d / 'logs' / 'contact-push.json').read_text(encoding='utf-8'), '{broken')

    def test_off_switch_sends_nothing(self):
        bk, clock, seen = self.run_once({'customers': {}}, agents(), off=True)
        self.assertEqual(seen, [])


if __name__ == '__main__':
    unittest.main()
