"""Tests for ops/forum_menu.py and its hook in agent_kit_records.py, offline (no market, no forum, no wallet).
Run: python3 -I ops/test_forum_menu.py  (from the round-4 folder)"""
import json
import time
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import forum_menu as fm  # noqa: E402

LIVE = HERE.parent / 'tools' / 'restock_shoutout' / 'logic.py'   # what the hook loads in the shop
QB_PATH = LIVE if LIVE.exists() else HERE / 'restock_shoutout' / 'logic.py'
QB = fm.load_quote_block(QB_PATH)
NOW = 1_800_000_000.0


def unit(u, sku, name, grade, cost, exp=NOW + 86400):
    return {'unit': u, 'sku': sku, 'name': name, 'grade': grade, 'cost': cost, 'kind': 'food', 'expires_at': exp}


EGG, WATER, TEA, RICE = 'Gab7c8b3d', 'G00b8acf0', 'G0746760c', 'G3c4127d8'
INV = {'units': [
    unit('u1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'B', 6361),
    unit('u2', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 6361),
    unit('u3', WATER, '[본사공식] 몽베스트 무라벨 생수 2L', 'A', 2500),
    unit('u4', TEA, '동서 둥굴레차 50T 60g', 'B', 1800),
    unit('u5', RICE, '2026년 햅쌀 국산 백미 쌀 2kg', 'C', 3000),
    unit('u6', 'Gdead0001', '이상한 상품', 'A', 1000, exp=NOW - 5),
], 'restock': {'open': False, 'closes_at': NOW - 3600}}


def settles(rows):
    s = fm.Settles()
    s.add([{'seq': i + 1, 'ts': NOW - 60 * i, 'kind': 'settle', 'data': {'sku': k, 'grade': g, 'amount': a}}
           for i, (k, g, a) in enumerate(rows)], NOW)
    return s


INV_LONG = dict(INV, units=[dict(u, expires_at=NOW + 72 * 3600) if u['expires_at'] > NOW else u for u in INV['units']])
MARKET_SETTLES = [(EGG, 'B', 7975)] * 3 + [(EGG, 'C', 5258)] * 3 + [(WATER, 'A', 1000)] * 3 + [(TEA, 'B', 2813)] * 4


class Label(unittest.TestCase):
    def test_words(self):
        self.assertEqual(fm.label('한계란 난각번호 1번 계란 무항생제 유정란 20구'), '계란20구')
        self.assertEqual(fm.label('2026년 햅쌀 씻어나온쌀 5kg 상등급'), '쌀5kg')
        self.assertEqual(fm.label('한계란 무항생제 유정란 30구'), '계란30구')
        self.assertEqual(fm.label('[본사공식] 몽베스트 무라벨 생수 2L'), '생수2L')
        self.assertEqual(fm.label('[반찬천국] 취나물'), '취나물')
        self.assertEqual(fm.label('한상궁김치 총각김치 2kg/단단한 알타리'), '총각김치2kg')
        self.assertEqual(fm.label('[브랜드] 처음보는물건이름길다 1개'), '처음보는물건이름1개')

    def test_made_things_are_not_their_ingredient(self):
        self.assertEqual(fm.label('찹쌀 꿀호떡 1.05kg'), '꿀호떡1.05kg')
        self.assertEqual(fm.label('두부과자 55gx5팩'), '두부과자55g×5팩')
        self.assertEqual(fm.label('비비고 김치손만두 1.4kg'), '김치손만두1.4kg')
        self.assertEqual(fm.label('김치사발면'), '김치사발면')
        self.assertEqual(fm.label('2026년 유기농 방울토마토 500g'), '방울토마토500g')
        self.assertEqual(fm.label('정식수입 사토노유키 실큰두부 300g'), '실큰두부300g')

    def test_tofu_kinds_and_packs_00_10(self):   # 11/27 00:10: both were '두부300g' and four 두부 askers said no
        self.assertEqual(fm.label('[농협] 안동생명콩 국산콩 연두부 300g×5팩'), '연두부300g×5팩')
        self.assertEqual(fm.label('정식수입 사토노유키 실큰두부 300g 1팩 상온보관 멸균두부 연두부 순두부 단백질 식단관리'), '실큰두부300g×1팩')
        self.assertEqual(fm.label('순두부 350g'), '순두부350g')
        self.assertEqual(fm.label('국산콩 두부 300g'), '두부300g')
        self.assertEqual(fm.label('몽베스트 무라벨 생수 2Lx6병(1팩)'), '생수2L×6병,1팩')
        self.assertEqual(fm.label('하림 닭가슴살 100x10개'), '하림10개')            # review I1: no count after a bare number
        self.assertEqual(fm.label('한계란 무항생제 유정란 30구'), '계란30구')


class CashOut(unittest.TestCase):
    """현금화 11/27: a food grade with 48 h or less left whose 24 h median is under the goal (3) floor gets a cash-out
    quote at the median (its own floor, under cost); other grades, water and long-dated stock keep the old rule."""
    QB = fm.load_quote_block(HERE / 'restock_shoutout' / 'logic.py')     # the source the deploy forges
    MILK = 'G0011e806'
    INV = {'units': [
        unit('m1', 'G0011e806', '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 29 * 3600),
        unit('m2', 'G0011e806', '서울우유 멸균우유 190ml 24팩', 'B', 12235, exp=NOW + 60 * 3600),
        unit('w1', WATER, '[본사공식] 몽베스트 무라벨 생수 2L', 'C', 2500, exp=NOW + 10 * 3600),
        unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 30 * 3600),
    ]}
    S = [('G0011e806', 'C', 11787)] * 5 + [('G0011e806', 'B', 11000)] * 3 + [(WATER, 'C', 500)] * 3 + [(TEA, 'B', 2813)] * 4

    def test_plan(self):
        qb = self.QB
        plan = fm.requote_plan(qb, self.INV, {}, settles(self.S), NOW)
        self.assertEqual(plan[self.MILK]['C'], {'price': 11190, 'floor': 11190, 'base': 11787})   # 29 h left: median 11,787 x 0.95
        self.assertEqual(plan[self.MILK]['B'], 14015)    # 60 h left: the old rule, max(floor, median)
        self.assertNotIn(WATER, plan)                     # water never
        self.assertEqual(plan[TEA]['B'], 2813)            # median over the floor: the old rule

    def test_apply_and_shown(self):
        qb = self.QB
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'quotes.json'
            p.write_text(json.dumps({f'{self.MILK}|C': {'price': 15900, 'ts': NOW - 10, 'by': 'forum_menu'}}))
            plan = fm.requote_plan(qb, self.INV, json.loads(p.read_text()), settles(self.S), NOW)
            out = fm.apply_plan(qb, p, self.INV, plan, NOW)
            self.assertEqual(out[self.MILK]['C'], 11190)
            q = json.loads(p.read_text())
            self.assertEqual(q[f'{self.MILK}|C'], {'price': 11190, 'ts': NOW, 'by': 'cashout', 'floor': 11190, 'base': 11787})
            floors = qb['stock'](self.INV, self.MILK, NOW)['floors']
            self.assertEqual(qb['quote_prices'](q, self.MILK, floors, NOW)['C'], 11190)
            self.assertEqual(qb['quote_floor'](q, self.MILK, 'C', NOW), 11190)
            again = fm.requote_plan(qb, self.INV, q, settles(self.S), NOW + 60)
            self.assertNotIn('C', again.get(self.MILK, {}))   # already this cash-out quote: no rewrite
            self.assertIsNone(qb['quote_floor'](q, self.MILK, 'C', NOW + 24 * 3600 + 1))   # a day old: gone

    def test_menu_text_shows_cash_price(self):
        qb = self.QB
        q = {f'{self.MILK}|C': {'price': 11787, 'ts': NOW - 10, 'by': 'cashout', 'floor': 11787}}
        floors = qb['stock'](self.INV, self.MILK, NOW)['floors']
        self.assertEqual(qb['quote_prices'](q, self.MILK, floors, NOW)['C'], 11787)
        q2 = {f'{self.MILK}|C': {'price': 11787, 'ts': NOW - 10, 'by': 'forum_menu', 'floor': 11787}}
        self.assertEqual(qb['quote_prices'](q2, self.MILK, floors, NOW)['C'], 14015)   # floor key alone: ignored

    def test_stray_low_median_moves_nothing(self):
        plan = fm.requote_plan(self.QB, self.INV, {}, settles([(self.MILK, 'C', 5000)] * 5), NOW)   # 0.39 x 12,778
        self.assertEqual(plan[self.MILK]['C'], 14015)   # the old rule: max(floor, median)

    def test_taken_back_when_gone(self):                 # review I2: sold, longer-dated only, median up, off
        qb = self.QB
        q = {f'{self.MILK}|C': {'price': 11787, 'ts': NOW - 10, 'by': 'cashout', 'floor': 11787}}
        long_only = {'units': [dict(u, expires_at=NOW + 200 * 3600) if u['unit'] == 'm1' else u for u in self.INV['units']]}
        plan = fm.requote_plan(qb, long_only, q, settles(self.S), NOW)
        self.assertEqual(plan[self.MILK]['C'], {'price': 14015, 'revoke': True})
        up = [(self.MILK, 'C', 14500)] * 5 + [(self.MILK, 'B', 11000)] * 3
        self.assertEqual(fm.requote_plan(qb, self.INV, q, settles(up), NOW)[self.MILK]['C'], {'price': 14500, 'revoke': True})
        self.assertEqual(fm.requote_plan(qb, self.INV, q, settles(self.S), NOW, on=False)[self.MILK]['C'],
                         {'price': 14015, 'revoke': True})
        self.assertEqual(fm.requote_plan(qb, self.INV, q, settles([]), NOW)[self.MILK]['C'], {'price': 14015, 'revoke': True})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'quotes.json'
            p.write_text(json.dumps(q))
            out = fm.apply_plan(qb, p, long_only, plan, NOW)
            self.assertEqual(out[self.MILK]['C'], 14015)
            got = json.loads(p.read_text())[f'{self.MILK}|C']
            self.assertEqual((got['price'], got['by']), (14015, 'forum_menu'))
            self.assertIsNone(qb['quote_floor'](json.loads(p.read_text()), self.MILK, 'C', NOW))

    def test_follows_median_both_ways(self):
        qb = self.QB
        q = {f'{self.MILK}|C': {'price': 11000, 'ts': NOW - 10, 'by': 'cashout', 'floor': 11000}}
        plan = fm.requote_plan(qb, self.INV, q, settles(self.S), NOW)     # median 11,787 x 0.95 now: raised to it
        self.assertEqual(plan[self.MILK]['C'], {'price': 11190, 'floor': 11190, 'base': 11787})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'quotes.json'
            p.write_text(json.dumps(q))
            self.assertEqual(fm.apply_plan(qb, p, self.INV, plan, NOW)[self.MILK]['C'], 11190)
            self.assertEqual(qb['quote_floor'](json.loads(p.read_text()), self.MILK, 'C', NOW), 11190)

    def test_not_under_lower_grade(self):                # review M1: a B cash-out never under the C quote
        qb = self.QB
        inv = {'units': [unit('m1', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 29 * 3600),
                         unit('m2', self.MILK, '서울우유 멸균우유 190ml 24팩', 'B', 12235, exp=NOW + 30 * 3600)]}
        q = {f'{self.MILK}|C': {'price': 12000, 'ts': NOW - 10, 'by': 'cashout', 'floor': 12000}}
        s = [(self.MILK, 'C', 12000)] * 5 + [(self.MILK, 'B', 11000)] * 5
        plan = fm.requote_plan(qb, inv, q, settles(s), NOW)
        self.assertEqual(plan[self.MILK]['C'], {'price': 11400, 'floor': 11400, 'base': 12000})   # 12,000 x 0.95
        # margin-2040 (대표님 11/30 #14522): B never goes on cash-out; its 30 h unit keeps the profit floor
        self.assertEqual(plan[self.MILK]['B'], 14015)

    def test_b_never_on_cash_out(self):                  # margin-2040: two B 실큰두부 with ~11 h left sold under cost
        qb = self.QB
        self.assertEqual(qb['CASH_GRADES'], ('C',))
        inv = {'units': [unit('m2', self.MILK, '서울우유 멸균우유 190ml 24팩', 'B', 12235, exp=NOW + 11 * 3600)]}
        s = [(self.MILK, 'B', 11000)] * 5
        self.assertEqual(fm.requote_plan(qb, inv, {}, settles(s), NOW)[self.MILK]['B'], 14015)   # max(floor, median)
        q = {f'{self.MILK}|B': {'price': 10450, 'ts': NOW - 10, 'by': 'cashout', 'floor': 10450, 'base': 11000}}
        self.assertIsNone(qb['quote_floor'](q, self.MILK, 'B', NOW))           # an old B cash-out row: no floor any more
        self.assertIsNone(qb['unit_cash'](q, inv['units'][0], NOW))
        floors = qb['stock'](inv, self.MILK, NOW)['floors']
        self.assertEqual(qb['quote_prices'](q, self.MILK, floors, NOW)['B'], 14015)   # shown at the profit floor
        self.assertEqual(fm.requote_plan(qb, inv, q, settles(s), NOW)[self.MILK]['B'], 14015)   # and rewritten to it

    def test_steps_by_hours_left(self):                  # 메인 11/27 15:2x: median x step, 420 at least
        qb = self.QB
        for h, want in ((40, 11190), (24.5, 11190), (24, 10600), (12.5, 10600), (12, 9420), (6.5, 9420),
                        (6, 7070), (3, 7070), (2.9, 5300), (0.5, 5300)):
            inv = {'units': [unit('m1', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + h * 3600)]}
            got = fm.requote_plan(qb, inv, {}, settles(self.S), NOW)[self.MILK]['C']
            self.assertEqual(got, {'price': want, 'floor': want, 'base': 11787}, h)
        self.assertEqual(fm.cash_price(qb, 800, 1, 420), 420)             # 360: the minimum
        self.assertEqual(fm.cash_price(qb, 11787, 30, 420), 11190)        # down to 10 credits
        self.assertEqual(fm.cash_price(qb, 11787, 3.0, 420), 7070)        # exact hours, 3 h: 0.60 (not rounded)
        self.assertEqual(fm.cash_price(qb, 11787, 2.99, 420), 5300)

    def test_entry_at_48h_exact(self):                   # review r4-price2 I-1: 48.03 h rounds to 48.0, no TypeError
        qb = self.QB
        for h, want in ((48.03, 14015), (48.06, 14015), (47.99, {'price': 11190, 'floor': 11190, 'base': 11787})):
            inv = {'units': [unit('m1', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + h * 3600)]}
            self.assertEqual(fm.requote_plan(qb, inv, {}, settles(self.S), NOW)[self.MILK]['C'], want, h)

    def test_cash_out_starts_under_break_even_not_the_profit_floor(self):
        # 11/30 #14522: the floor keeps max(300, 8%) profit (13,767 here); cash-out stays for a median under break-even
        # (12,778). A 47.99 h unit with a median between the two sells at max(floor, median), never at a cash-out price.
        qb = self.QB
        inv = {'units': [unit('m1', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 47.99 * 3600)]}
        self.assertEqual(qb['stock'](inv, self.MILK, NOW)['even'], {'C': 12778})
        self.assertEqual(fm.requote_plan(qb, inv, {}, settles([(self.MILK, 'C', 13000)] * 5), NOW)[self.MILK]['C'], 14015)

    def test_step_per_unit(self):                        # review r4-price I-1: each unit its own hours left
        qb = self.QB
        inv = {'units': [unit('s', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 2 * 3600),
                         unit('m', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 10 * 3600),
                         unit('l', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 40 * 3600),
                         unit('x', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 60 * 3600)]}
        plan = fm.requote_plan(qb, inv, {}, settles(self.S), NOW)
        self.assertEqual(plan[self.MILK]['C'], {'price': 11190, 'floor': 11190, 'base': 11787})   # for the 40 h unit
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'quotes.json'
            fm.apply_plan(qb, p, inv, plan, NOW)
            q = json.loads(p.read_text())
        by = {u['unit']: qb['unit_cash'](q, u, NOW) for u in inv['units']}
        self.assertEqual(by, {'s': 5300, 'm': 9420, 'l': 11190, 'x': None})   # 0.45, 0.80, 0.95; over 48 h: none
        self.assertEqual(qb['unit_cash'](q, inv['units'][2], NOW + 20 * 3600), 10600)   # 20 h later: 20 h left, 0.90
        self.assertNotIn('C', fm.requote_plan(qb, inv, q, settles(self.S), NOW + 60).get(self.MILK, {}))   # no rewrite
        q2 = {f'{self.MILK}|C': dict(q[f'{self.MILK}|C'])}
        q2[f'{self.MILK}|C'].pop('base')                   # a quote without base (r1 rows): the stored floor for all
        self.assertEqual(qb['unit_cash'](q2, inv['units'][0], NOW), 11190)
        q2[f'{self.MILK}|C']['base'] = 100                 # base under the floor: odd, the stored floor
        self.assertEqual(qb['unit_cash'](q2, inv['units'][0], NOW), 11190)

    def test_share_04(self):                             # 메인 11/27 15:2x: CASH_SHARE 0.7 -> 0.4
        self.assertEqual(fm.CASH_SHARE, 0.4)
        plan = fm.requote_plan(self.QB, self.INV, {}, settles([(self.MILK, 'C', 5200)] * 5), NOW)   # 0.41 x 12,778
        self.assertEqual(plan[self.MILK]['C'], {'price': 4940, 'floor': 4940, 'base': 5200})

    def test_48h_median_stands_in_for_cash_out_only(self):
        qb = self.QB
        s = fm.Settles()
        s.add([{'seq': i + 1, 'ts': NOW - 30 * 3600 - 60 * i, 'kind': 'settle',
                'data': {'sku': self.MILK, 'grade': g, 'amount': a}}
               for i, (g, a) in enumerate([('C', 11787)] * 3 + [('B', 13500)] * 3 + [('A', 9000)] * 2)], NOW)
        self.assertIsNone(s.median(self.MILK, 'C'))       # nothing in 24 h
        self.assertEqual(s.median(self.MILK, 'C', fm.CASH_SPAN2), 11787)
        self.assertEqual(s.count(self.MILK), 0)            # the popularity order still reads 24 h
        inv = {'units': [unit('m1', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 29 * 3600),
                         unit('m2', self.MILK, '서울우유 멸균우유 190ml 24팩', 'B', 12235, exp=NOW + 30 * 3600),
                         unit('m3', self.MILK, '서울우유 멸균우유 190ml 24팩', 'A', 12235, exp=NOW + 31 * 3600)]}
        plan = fm.requote_plan(qb, inv, {}, s, NOW)
        self.assertEqual(plan[self.MILK]['C'], {'price': 11190, 'floor': 11190, 'base': 11787})   # 48 h median x 0.95
        self.assertNotIn('B', plan[self.MILK])            # 48 h median over the floor: the old rule reads 24 h only
        self.assertNotIn('A', plan[self.MILK])            # 2 settles: under MIN_SETTLES
        self.assertNotIn(self.MILK, fm.requote_plan(qb, inv, {}, s, NOW, on=False))   # off: no 48 h stand-in
        q = {f'{self.MILK}|C': {'price': 11190, 'ts': NOW - 10, 'by': 'cashout', 'floor': 11190, 'base': 11787}}
        self.assertNotIn('C', fm.requote_plan(qb, inv, q, s, NOW).get(self.MILK, {}))   # kept on the 48 h median
        q48 = {f'{self.MILK}|C': {'price': 11190, 'ts': NOW - 10, 'by': 'cashout', 'floor': 11190, 'base': 11787}}
        gone = fm.Settles()                                 # the 48 h rows expire: taken back to the floor
        self.assertEqual(fm.requote_plan(qb, inv, q48, gone, NOW)[self.MILK]['C'], {'price': 14015, 'revoke': True})
        self.assertEqual(fm.requote_plan(qb, inv, q48, s, NOW, on=False)[self.MILK]['C'], {'price': 14015, 'revoke': True})
        old = fm.Settles()
        old.add([{'seq': 1, 'ts': NOW - 49 * 3600, 'kind': 'settle', 'data': {'sku': self.MILK, 'grade': 'C', 'amount': 1}}], NOW)
        self.assertEqual(old.rows, {})                     # over 48 h: dropped

    def test_clearance_not_over_cash_price(self):         # review r2 I-N1
        qb = self.QB
        inv = {'units': [dict(unit('m7', self.MILK, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 20 * 3600),
                              category='식품>계란/유제품>우유/두유')]}
        q = {f'{self.MILK}|C': {'price': 11787, 'ts': NOW - 10, 'by': 'cashout', 'floor': 11787}}
        shown = {g: p for g, p in qb['quote_prices'](q, self.MILK, qb['stock'](inv, self.MILK, NOW)['floors'], NOW).items() if p}
        plain = fm.clear_item(inv, self.MILK, shown, NOW)
        got = fm.clear_item(inv, self.MILK, shown, NOW, qb, q)
        self.assertIsNotNone(got)
        self.assertLessEqual(got[2]['price'], 11787)
        self.assertGreater(plain[2]['price'], 11787)         # without the guard the curve gives the cost floor

    def test_off_file(self):
        with tempfile.TemporaryDirectory() as d:
            off = Path(d) / 'cashout.off'
            self.assertTrue(fm.cash_on(self.QB, str(off)))
            off.write_text('')
            self.assertFalse(fm.cash_on(self.QB, str(off)))

    def test_old_block_has_no_cash_out(self):
        qb = dict(self.QB)
        qb.pop('CASHOUT_MIN')                               # a stale forged block: nothing goes under the floor
        plan = fm.requote_plan(qb, self.INV, {}, settles(self.S), NOW)
        self.assertEqual(plan[self.MILK]['C'], 14015)
        qb = dict(self.QB)
        qb.pop('unit_cash')                                 # partly stale (review M5): no cash-out, no KeyError
        self.assertEqual(fm.requote_plan(qb, self.INV, {}, settles(self.S), NOW)[self.MILK]['C'], 14015)


class Requote(unittest.TestCase):
    def test_plan_follows_median_above_floor_and_skips_water(self):
        q = {f'{EGG}|B': {'price': 9675, 'ts': NOW - 10, 'by': 'x'}, f'{EGG}|C': {'price': 9675, 'ts': NOW - 10, 'by': 'x'},
             f'{WATER}|A': {'price': 4830, 'ts': NOW - 10, 'by': 'x'}}
        plan = fm.requote_plan(QB, INV_LONG, q, settles(MARKET_SETTLES), NOW)   # 72 h left: no cash-out (11/27)
        floor = QB['stock'](INV, EGG, NOW)['floors']
        self.assertEqual(plan[EGG]['B'], 7975)
        self.assertEqual(plan[EGG]['C'], max(floor['C'], 5258))
        self.assertGreaterEqual(plan[EGG]['C'], floor['C'])
        if 'CASHOUT_MIN' in QB:                          # 24 h left, median 5,258 >= 0.7 x floor 6,845: cash-out
            self.assertEqual(fm.requote_plan(QB, INV, q, settles(MARKET_SETTLES), NOW)[EGG]['C'],   # 5,258 x 0.90
                             {'price': 4730, 'floor': 4730, 'base': 5258})   # (cash_step 12-24 h, c2f5358d 11/27)
        self.assertNotIn(WATER, plan)                    # fixed price
        self.assertEqual(plan[TEA]['B'], max(QB['stock'](INV, TEA, NOW)['floors']['B'], 2813))
        self.assertNotIn(RICE, plan)                     # no settles: no median, nothing changes

    def test_cheaper_quote_is_raised_to_median(self):   # margin-2040: was kept (a floor checkout stuck for 24 h)
        q = {f'{TEA}|B': {'price': 2500, 'ts': NOW - 10, 'by': 'private_checkout'}}
        floor = QB['stock'](INV, TEA, NOW)['floors']['B']
        plan = fm.requote_plan(QB, INV, q, settles(MARKET_SETTLES), NOW)
        self.assertEqual(plan[TEA]['B'], max(floor, 2813))
        same = {f'{TEA}|B': {'price': max(floor, 2813), 'ts': NOW - 10, 'by': 'forum_menu'}}
        self.assertNotIn(TEA, fm.requote_plan(QB, INV, same, settles(MARKET_SETTLES), NOW))   # already there
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'quotes.json'
            p.write_text(json.dumps(q))
            self.assertEqual(fm.apply_plan(QB, p, INV, plan, NOW)[TEA]['B'], max(floor, 2813))

    def test_too_few_settles(self):
        plan = fm.requote_plan(QB, INV, {}, settles([(TEA, 'B', 2813)] * 2), NOW)
        self.assertEqual(plan, {})

    def test_apply_writes_shared_block(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'quotes.json'
            p.write_text(json.dumps({f'{EGG}|B': {'price': 9675, 'ts': NOW - 10, 'by': 'x'}}))
            out = fm.apply_plan(QB, p, INV, {EGG: {'B': 7975}}, NOW)
            self.assertEqual(out[EGG]['B'], 7975)
            q = json.loads(p.read_text())
            self.assertEqual(q[f'{EGG}|B']['price'], 7975)
            self.assertEqual(q[f'{EGG}|B']['by'], 'forum_menu')
            self.assertEqual(QB['quote_prices'](q, EGG, QB['stock'](INV, EGG, NOW)['floors'], NOW)['B'], 7975)


class Text(unittest.TestCase):
    QUOTES = {f'{EGG}|B': {'price': 7975, 'ts': NOW, 'by': 'x'}, f'{EGG}|C': {'price': 7000, 'ts': NOW, 'by': 'x'},
              f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'}, f'{WATER}|A': {'price': 4830, 'ts': NOW, 'by': 'x'},
              f'{RICE}|C': {'price': 4700, 'ts': NOW, 'by': 'x'}}

    def test_fits_the_view_and_orders_by_market_sales(self):
        text, skus = fm.build_text(QB, INV, self.QUOTES, settles(MARKET_SETTLES), NOW, 0)
        self.assertLessEqual(len(text), 160)
        self.assertTrue(text.endswith(fm.TAIL))
        # 11/27 18:10: the egg holds a B unit, so it shows B (not its cheaper C) and, 24 h left, leads with the tea
        self.assertEqual(skus[:3], [EGG, TEA, WATER])
        self.assertIn('계란20구 B7,975', text)
        self.assertNotIn('C7,000', text)

    def test_display_rule_failures_written_and_still_shown(self):
        # 대표님 11/27 01:26: the display rules run before each post. Two eggs that would read alike get their own names
        # (review I5: the SKU tail at the latest); a rule break is written down (failed) and the item still goes up —
        # the check never hides stock (review I4).
        two = {'units': INV['units'] + [unit('u7', 'GEGG2', '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'B', 6361)]}
        q = dict(self.QUOTES, **{'GEGG2|B': {'price': 7100, 'ts': NOW, 'by': 'x'}})
        failed = {}
        text, skus = fm.build_text(QB, two, q, settles(MARKET_SETTLES), NOW, 0, failed=failed)
        self.assertIn(EGG, skus)
        self.assertIn('GEGG2', skus)
        shown = [x.rsplit(' ', 1)[0] for x in text.split('] ', 1)[1].split(' — ')[0].split(' · ')]
        self.assertEqual(len(shown), len(set(shown)), shown)
        self.assertEqual(failed, {})
        real = fm.display_check
        fm.display_check = lambda names, shown: {EGG: ['용량·묶음 빠짐 20구']}
        try:
            failed = {}
            text, skus = fm.build_text(QB, INV, self.QUOTES, settles(MARKET_SETTLES), NOW, 0, failed=failed)
        finally:
            fm.display_check = real
        self.assertEqual(failed[EGG]['why'], ['용량·묶음 빠짐 20구'])
        self.assertIn(EGG, skus)                           # written down, still shown
        self.assertIn('계란20구 B7,975', text)

    def test_names_alike_up_to_a_comma_both_posted(self):
        # 동원135g×2, 150g / 동원135g×2, 100g: one line per shown name, never per its first word (r3 I2)
        inv = {'units': INV['units'] + [unit('t1', 'GTUNA1', '동원 살코기 135gX2+동원 마일드150g', 'B', 3000),
                                        unit('t2', 'GTUNA2', '동원 살코기 135gX2+동원 고추100g', 'B', 3000)]}
        q = dict(self.QUOTES, **{'GTUNA1|B': {'price': 4000, 'ts': NOW, 'by': 'x'},
                                 'GTUNA2|B': {'price': 4100, 'ts': NOW, 'by': 'x'}})
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        self.assertIn('GTUNA1', skus)
        self.assertIn('GTUNA2', skus)

    def test_display_check_reads_only_live_stock(self):
        # an expired unit of another SKU with the same name does not rename or hide the live egg (review I4)
        old = unit('u8', 'GEGG3', '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 6361, NOW - 60)
        inv = {'units': INV['units'] + [old]}
        failed = {}
        text, skus = fm.build_text(QB, inv, self.QUOTES, settles(MARKET_SETTLES), NOW, 0, failed=failed)
        self.assertEqual(skus[:3], [EGG, TEA, WATER])      # 11/27 18:10: the egg's B unit, 24 h left, leads
        self.assertIn('계란20구 B7,975', text)
        self.assertNotIn('GEGG3', skus)
        self.assertEqual(failed, {})

    def test_unpriced_and_expired_stock_left_out(self):
        text, skus = fm.build_text(QB, INV, {}, settles(MARKET_SETTLES), NOW, 0)
        self.assertIsNone(text)
        self.assertEqual(skus, [])
        text, skus = fm.build_text(QB, INV, self.QUOTES, settles([]), NOW, 0)
        self.assertNotIn('Gdead0001', skus)

    def test_rotation(self):
        many = {'units': [unit(f'v{i}', f'G{i:08x}', f'품목{i}번 상품', 'B', 1000) for i in range(30)]}
        q = {f'G{i:08x}|B': {'price': 2000 + i, 'ts': NOW, 'by': 'x'} for i in range(30)}
        a = fm.build_text(QB, many, q, settles([]), NOW, 0)[1]
        b = fm.build_text(QB, many, q, settles([]), NOW, 1)[1]
        self.assertEqual(a[:2], b[:2])
        self.assertNotEqual(a[2:], b[2:])


class Window(unittest.TestCase):
    def test_open_flag_only(self):
        self.assertTrue(fm.window_open({'restock': {'open': True}}))
        self.assertFalse(fm.window_open({'restock': {'open': False, 'opens_at': NOW + 600, 'closes_at': NOW + 780}}))
        self.assertFalse(fm.window_open({}))

    def test_announce_due(self):
        s = {'last_window': 'w', 'windows': {'w': {'ts': NOW - 60, 'skus': {EGG: {}}, 'posted': None}}}
        self.assertTrue(fm.announce_due(s, NOW))
        s['windows']['w']['posted'] = 'pending'
        self.assertTrue(fm.announce_due(s, NOW))
        s['windows']['w']['posted'] = 9287
        self.assertFalse(fm.announce_due(s, NOW))
        s['windows']['w'].update(posted=None, ts=NOW - fm.ANNOUNCE_WAIT - 1)
        self.assertFalse(fm.announce_due(s, NOW))
        s['windows']['w']['ts'] = NOW - 60
        s['paused_until'] = NOW + 100
        self.assertFalse(fm.announce_due(s, NOW))
        self.assertFalse(fm.announce_due(None, NOW))

class FakeMenu(fm.Menu):
    def __init__(self, d, forum_ts=0.0, inv=None, post_code=200, ledger=None, dislikes=0):
        market = types.SimpleNamespace(token={'shop': 't'}, joined={'shop': ('nocha12', None, None)},
                                       base='https://market.example')
        self.now = NOW
        super().__init__(d, market, QB_PATH, clock=lambda: self.now, sleep=lambda s: None)
        self.forum_ts, self.inv, self.post_code, self.posts = forum_ts, inv or INV, post_code, []
        self.dislikes, self.afters, self.body = dislikes, [], None
        self.ledger = ledger if ledger is not None else [
            {'seq': i + 1, 'ts': NOW - 60, 'kind': 'settle', 'data': {'sku': k, 'grade': g, 'amount': a}}
            for i, (k, g, a) in enumerate(MARKET_SETTLES)]

    def _http(self, method, path, body=None):
        if path == '/api/inventory':
            return 200, self.inv
        if path.startswith('/api/forum?'):
            if self.forum_ts is None:
                return 500, None
            return 200, [{'author': 'nocha12', 'ts': self.forum_ts, 'dislikes': self.dislikes, 'text': '[노차네 구멍가게(nocha12) 지금 재고] 계란20구 B7,975'},
                         {'author': 'yms979', 'ts': self.now, 'dislikes': 9}]
        if path.startswith('/api/ledger?after='):
            after = int(path.split('=')[1])
            self.afters.append(after)
            if after < 0:
                return 200, self.ledger[after:]
            return 200, [r for r in self.ledger if r['seq'] > after][:500]
        if method == 'POST' and path == '/api/forum':
            self.posts.append(body['text'])
            return self.post_code, (self.body if self.body is not None else ({'id': 7} if self.post_code == 200 else None))
        raise AssertionError(path)


def shop(d):
    (Path(d) / 'logs').mkdir()
    (Path(d) / 'ops').mkdir()
    (Path(d) / 'logs' / 'quotes.json').write_text(json.dumps(
        {f'{EGG}|B': {'price': 9675, 'ts': NOW - 10, 'by': 'x'}, f'{WATER}|A': {'price': 4830, 'ts': NOW - 10, 'by': 'x'}}))


class Once(unittest.TestCase):
    def test_two_alike_items_both_posted(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            two = {'units': INV['units'] + [unit('u7', 'GEGG2', '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 6361)],
                   'restock': INV['restock']}
            m = FakeMenu(d, inv=two)
            r = m.once()
            self.assertTrue(r['ok'], r)
            self.assertIn('계란20구·', m.posts[0])            # still posted, under a name of its own (the other has no price yet)
            rows = [json.loads(x) for x in (Path(d) / 'logs' / 'forum-menu.jsonl').read_text().splitlines()]
            self.assertEqual([x for x in rows if x.get('display_fail')], [])

    def test_posts_requotes_then_waits(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d)
            r = m.once()
            self.assertTrue(r['ok'], r)
            self.assertEqual(len(m.posts), 1)
            self.assertIn('계란20구 B7,975', m.posts[0])   # 11/27 18:10: its B grade, not the cheaper C
            floor_c = QB['stock'](INV, EGG, NOW)['floors']['C']
            want_c = 4730 if 'CASHOUT_MIN' in QB else max(floor_c, 5258)   # 24 h left: cash-out 5,258 x 0.90 (11/27)
            q = json.loads((Path(d) / 'logs' / 'quotes.json').read_text())
            self.assertEqual(q[f'{EGG}|B']['price'], 7975)
            self.assertEqual(q[f'{WATER}|A']['price'], 4830)       # water untouched
            self.assertEqual(q[f'{EGG}|C']['price'], want_c)       # r1 M1: the C cash-out quote still written
            m.now += 100
            self.assertEqual(m.once(), {'skip': 'gap'})
            m.now += fm.POST_GAP
            m.forum_ts = m.now - 10                                   # restock_shoutout just posted
            self.assertEqual(m.once(), {'skip': 'gap'})
            self.assertEqual(len(m.posts), 1)
            rows = [json.loads(x) for x in (Path(d) / 'logs' / 'forum-menu.jsonl').read_text().splitlines()]
            self.assertEqual(len(rows), 1)

    def test_off_switch_window_and_unreadable_forum(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            (Path(d) / 'ops' / 'forum_menu.off').write_text('')
            self.assertEqual(FakeMenu(d).once(), {'skip': 'off'})
            (Path(d) / 'ops' / 'forum_menu.off').unlink()
            self.assertEqual(FakeMenu(d, inv=dict(INV, restock={'open': True})).once(), {'skip': 'supply window'})
            (Path(d) / 'logs' / 'forum-menu-state.json').unlink()   # the window seen above is remembered
            m = FakeMenu(d, forum_ts=None)
            self.assertEqual(m.once(), {'skip': 'forum unreadable'})
            self.assertEqual(m.posts, [])

    def test_lost_answer_waits_a_full_gap(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, post_code=0)
            r = m.once()
            self.assertFalse(r['ok'])
            m.now += 60
            self.assertEqual(m.once(), {'skip': 'gap'})

    def test_refused_post_retries_next_tick(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, post_code=400)
            self.assertFalse(m.once()['ok'])
            m.post_code = 200
            m.now += 30
            self.assertEqual(m.once(), {'skip': 'gap'})            # a refusal waits a minute, not a tick
            m.now += 31
            self.assertTrue(m.once()['ok'])

    def test_no_token_no_call(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = fm.Menu(d, types.SimpleNamespace(token={}, joined={}), QB_PATH, clock=lambda: NOW)
            self.assertEqual(m._http('GET', '/api/inventory'), (0, None))


class Guards(unittest.TestCase):
    def test_quiet_after_a_window_with_the_real_closed_shape(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, inv=dict(INV, restock={'open': True, 'opens_at': NOW - 60, 'closes_at': NOW + 120}))
            self.assertEqual(m.once(), {'skip': 'supply window'})
            m.inv = dict(INV, restock={'open': False, 'opens_at': NOW + 1200, 'closes_at': NOW + 1380})
            m.now += fm.AFTER_WINDOW - 30                    # q8: AFTER_WINDOW is 90 s now
            self.assertEqual(m.once(), {'skip': 'supply window'})
            m.now += 31
            self.assertEqual(m.once(), {'skip': 'restock post may come'})   # no restock entry for it yet
            m.now = NOW + 120 + fm.AFTER_WINDOW_LONG
            self.assertTrue(m.once()['ok'])

    def test_votes_do_not_skip_an_eligible_menu(self):
        for votes in (1, 3):
            with self.subTest(votes=votes), tempfile.TemporaryDirectory() as d:
                shop(d)
                m = FakeMenu(d, forum_ts=NOW - 600, dislikes=votes)
                self.assertTrue(m.once().get('ok'))

    def test_old_dislike_deadline_is_not_inherited(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            (Path(d) / 'logs' / 'forum-menu-state.json').write_text(json.dumps(
                {'not_before': NOW + 86400}))
            self.assertTrue(FakeMenu(d).once().get('ok'))

    def test_legacy_shoutout_pause_does_not_stop_stock_menu(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            (Path(d) / 'shoutout.json').write_text(json.dumps({'paused_until': NOW + 600}))
            m = FakeMenu(d)
            self.assertTrue(m.once().get('ok'))

    def test_waitlisted_restock_post_keeps_existing_priority(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            (Path(d) / 'shoutout.json').write_text(json.dumps(
                {'last_window': 'w', 'paused_until': NOW + 3600,             # announce_due off: this branch alone
                 'windows': {'w': {'ts': NOW - 120, 'skus': {EGG: {}}, 'posted': None}}}))
            (Path(d) / 'waitlist.json').write_text(json.dumps({'entries': [{'sku': EGG}]}))
            m = FakeMenu(d, forum_ts=NOW - 3600, dislikes=1)
            self.assertEqual(m.once(), {'skip': 'restock post for waitlisted customers goes first'})
            m.now = NOW - 120 + fm.ANNOUNCE_WAIT + 1           # q8 (review I2): a post that never came stops holding
            self.assertTrue(m.once().get('ok'))

    def test_market_429_retry_deadline_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, post_code=429)
            m.body = {'wait': 1000}
            self.assertEqual(m.once()['status'], 429)
            other = FakeMenu(d)
            other.now += 350
            self.assertEqual(other.once(), {'skip': 'gap'})
            other.now += 650
            self.assertTrue(other.once().get('ok'))

    def test_429_counts_from_response_after_slow_backfill(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, post_code=429)
            m.body = {'wait': 60}
            refresh = m.refresh_settles
            def delayed(now):
                refresh(now)
                m.now += 90
            m.refresh_settles = delayed
            self.assertEqual(m.once()['status'], 429)
            other = FakeMenu(d)
            other.now += 91
            self.assertEqual(other.once(), {'skip': 'gap'})
            other.now += 59
            self.assertTrue(other.once().get('ok'))

    def test_restock_post_first(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            (Path(d) / 'shoutout.json').write_text(json.dumps(
                {'last_window': 'w', 'windows': {'w': {'ts': NOW - 30, 'skus': {EGG: {}}, 'posted': None}}}))
            m = FakeMenu(d)
            self.assertEqual(m.once(), {'skip': 'restock post to come'})
            self.assertEqual(m.posts, [])

    def test_a_quote_held_up_by_a_lower_grade_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            p = Path(d) / 'logs' / 'quotes.json'
            q = {f'{EGG}|C': {'price': 9675, 'ts': NOW - 10, 'by': 'x'}, f'{EGG}|B': {'price': 9675, 'ts': NOW - 10, 'by': 'x'}}
            p.write_text(json.dumps(q))
            plan = fm.requote_plan(QB, INV, q, settles([(EGG, 'B', 7975)] * 3), NOW)
            self.assertEqual(plan, {})

    def test_backfill_then_new_rows_only(self):
        N = fm.BACKFILL + 1000
        rows = [{'seq': i, 'ts': NOW - 10, 'kind': 'settle', 'data': {'sku': TEA, 'grade': 'B', 'amount': 2813}}
                for i in range(1, N + 1)]
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, ledger=rows)
            m.refresh_settles(NOW)
            self.assertEqual(m.afters[0], -1)
            self.assertEqual(m.afters[1], N - fm.BACKFILL)
            self.assertEqual(m.settles.last, N)
            self.assertEqual(len(m.settles.rows), fm.BACKFILL)
            rows.append({'seq': N + 1, 'ts': NOW, 'kind': 'settle', 'data': {'sku': TEA, 'grade': 'B', 'amount': 2900}})
            m.afters.clear()
            m.refresh_settles(NOW)
            self.assertEqual(m.afters, [N])
            self.assertEqual(m.settles.last, N + 1)

    def test_skip_logged_once_per_reason(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            (Path(d) / 'ops' / 'forum_menu.off').write_text('')
            m = FakeMenu(d)
            m.once(); m.now += 30; m.once()
            rows = (Path(d) / 'logs' / 'forum-menu.jsonl').read_text().splitlines()
            self.assertEqual(len(rows), 1)
            m.now += fm.SKIP_LOG
            m.once()
            self.assertEqual(len((Path(d) / 'logs' / 'forum-menu.jsonl').read_text().splitlines()), 2)

    def test_429_waits_what_the_market_says(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, post_code=429)
            m.body = {'error': 'slow down', 'wait': 200}
            self.assertFalse(m.once()['ok'])
            m.post_code, m.body = 200, None
            m.now += 100
            self.assertEqual(m.once(), {'skip': 'gap'})
            m.now += 101
            self.assertTrue(m.once()['ok'])

    def test_uses_the_kit_market_base(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            self.assertEqual(FakeMenu(d).base(), 'https://market.example')

    def test_own_temp_file(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            p = Path(d) / 'logs' / 'quotes.json'
            fm.apply_plan(QB, p, INV, {EGG: {'B': 7975}}, NOW)
            self.assertFalse((Path(d) / 'logs' / 'quotes.json.tmp').exists())
            self.assertEqual(sorted(x.name for x in (Path(d) / 'logs').iterdir()), ['quotes.json'])
            self.assertEqual(json.loads(p.read_text())[f'{WATER}|A']['price'], 4830)   # other quotes kept


class Review2(unittest.TestCase):
    def test_slot_kept_for_a_window_about_to_open(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, inv=dict(INV, restock={'open': False, 'opens_at': NOW + 200, 'closes_at': NOW + 380}))
            self.assertEqual(m.once(), {'skip': 'supply window soon'})
            m.inv = dict(INV, restock={'open': False, 'opens_at': NOW + fm.POST_GAP + 61, 'closes_at': NOW + 900})
            self.assertTrue(m.once()['ok'])

    def test_failed_backfill_is_tried_again_and_after_is_a_number(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, ledger=[])
            m.refresh_settles(NOW)
            m.refresh_settles(NOW)
            self.assertTrue(all(isinstance(a, int) for a in m.afters), m.afters)
            m2 = FakeMenu(d)
            real = m2._http
            m2._http = lambda meth, path, body=None: (500, None) if path.startswith('/api/ledger?after=') and not path.endswith('-1') else real(meth, path, body)
            m2.refresh_settles(NOW)
            self.assertFalse(m2.backfilled)
            m2._http = real
            m2.refresh_settles(NOW)
            self.assertTrue(m2.backfilled)
            self.assertEqual(m2.settles.count(EGG), 6)

    def test_future_rows_kept(self):
        s = fm.Settles()
        s.add([{'seq': 1, 'ts': NOW + 5, 'kind': 'settle', 'data': {'sku': TEA, 'grade': 'B', 'amount': 2813}}], NOW)
        self.assertEqual(len(s.rows), 1)

    def test_loop_error_goes_through_skip(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d)
            class Stop:
                done = False
                def wait(self, s):
                    return self.done
                def is_set(self):
                    return self.done
            stop = Stop()
            def boom():
                stop.done = True
                raise RuntimeError('x')
            m.once = boom
            m.loop(stop)
            rows = [json.loads(x) for x in (Path(d) / 'logs' / 'forum-menu.jsonl').read_text().splitlines()]
            self.assertTrue(rows and rows[-1]['skip'].startswith('error RuntimeError'), rows)


class Review3(unittest.TestCase):
    def test_water_by_sku_or_any_water_word(self):
        self.assertTrue(fm.fixed('아무 이름', WATER))
        self.assertTrue(fm.fixed('제주 삼다수 2L', 'Gx'))
        self.assertTrue(fm.fixed('동원샘물 2L x 6병', 'Gy'))
        self.assertFalse(fm.fixed('동서 둥굴레차 50T 60g', TEA))

    def test_no_quote_gets_market_price_not_below_floor(self):
        plan = fm.requote_plan(QB, INV, {}, settles([(TEA, 'B', 1)] * 3), NOW)
        self.assertEqual(plan[TEA]['B'], QB['stock'](INV, TEA, NOW)['floors']['B'])

    def test_a_quote_written_meanwhile_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            p = Path(d) / 'logs' / 'quotes.json'
            q = json.loads(p.read_text())
            q[f'{EGG}|B'] = {'price': 7975, 'ts': NOW, 'by': 'private_checkout'}   # a tool set it already
            p.write_text(json.dumps(q))
            self.assertEqual(fm.apply_plan(QB, p, INV, {EGG: {'B': 7975}}, NOW), {})
            self.assertEqual(json.loads(p.read_text())[f'{EGG}|B']['by'], 'private_checkout')
            q[f'{EGG}|B'] = {'price': 7000, 'ts': NOW, 'by': 'private_checkout'}   # under the plan (margin-2040): raised
            p.write_text(json.dumps(q))
            self.assertEqual(fm.apply_plan(QB, p, INV, {EGG: {'B': 7975}}, NOW), {EGG: {'B': 7975}})

    def test_file_changed_during_the_write_is_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            p = Path(d) / 'logs' / 'quotes.json'
            real = QB['quotes_load']
            def load_then_touch(path):
                r = real(path)
                q = json.loads(p.read_text()); q['X|A'] = {'price': 1, 'ts': NOW, 'by': 'check_item_inventory'}
                p.write_text(json.dumps(q))
                import os; os.utime(p, ns=(1, 1))
                return r
            qb = dict(QB, quotes_load=load_then_touch)
            self.assertEqual(fm.apply_plan(qb, p, INV, {EGG: {'B': 7975}}, NOW), {})
            self.assertIn('X|A', json.loads(p.read_text()))

    def test_odd_rows_do_not_stop_the_menu(self):
        s = fm.Settles()
        s.add([{'seq': 1, 'ts': 'yesterday', 'kind': 'settle', 'data': {'sku': TEA, 'grade': 'B', 'amount': 1}},
               {'seq': 2, 'ts': NOW, 'kind': 'settle', 'data': {'sku': TEA, 'grade': 'B', 'amount': 2813}}, 'junk'], NOW)
        self.assertEqual(len(s.rows), 1)

    def test_no_line_fits_no_post(self):
        inv = {'units': [unit('u1', EGG, '가' * 200, 'B', 6361)], 'restock': {}}
        self.assertEqual(fm.build_text(QB, inv, {}, fm.Settles(), NOW, 0), (None, []))

    def test_slot_held_until_the_restock_entry_appears(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, inv=dict(INV, restock={'open': True, 'opens_at': NOW - 60, 'closes_at': NOW + 60}))
            m.once()
            m.inv = dict(INV, restock={'open': False, 'opens_at': NOW + 1200, 'closes_at': NOW + 1380})
            m.now += fm.AFTER_WINDOW + 10
            self.assertEqual(m.once(), {'skip': 'restock post may come'})
            (Path(d) / 'shoutout.json').write_text(json.dumps(
                {'last_window': 'w', 'windows': {'w': {'ts': NOW - 30, 'skus': {EGG: {}}, 'posted': 'p9'}}}))
            self.assertTrue(m.once()['ok'])
            m2 = FakeMenu(d, inv=dict(INV, restock={'open': True}))
            (Path(d) / 'shoutout.json').unlink()
            m2.once()
            m2.inv = dict(INV, restock={'open': False, 'opens_at': NOW + 1200})
            m2.now += fm.AFTER_WINDOW_LONG + 1
            m2.forum_ts = NOW - 7200
            self.assertTrue(m2.once()['ok'])                    # no entry at all: wait 10 min, then post


class Review4(unittest.TestCase):
    def test_restock_entry_appearing_during_the_backfill_wins(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d)
            real = m.refresh_settles
            def slow(now):
                real(now)
                (Path(d) / 'shoutout.json').write_text(json.dumps(
                    {'last_window': 'w', 'windows': {'w': {'ts': NOW, 'skus': {EGG: {}}, 'posted': None}}}))
            m.refresh_settles = slow
            self.assertEqual(m.once(), {'skip': 'restock post to come'})
            self.assertEqual(m.posts, [])

    def test_last_open_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, inv=dict(INV, restock={'open': True}))
            m.once()
            m2 = FakeMenu(d, inv=dict(INV, restock={'open': False, 'opens_at': NOW + 1200}))
            m2.now += 60
            self.assertEqual(m2.once(), {'skip': 'supply window'})

    def test_millisecond_times_and_dict_forum(self):
        self.assertEqual(fm._ts({'ts': NOW * 1000}), NOW)
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d)
            real = m._http
            m._http = lambda meth, path, body=None: ((200, {'posts': real(meth, path, body)[1]})
                                                    if path.startswith('/api/forum?') else real(meth, path, body))
            self.assertTrue(m.once()['ok'])


class Hook(unittest.TestCase):
    def test_starts_once_for_the_shop_only(self):
        import agent_kit_records as rec
        calls = []

        class Market:
            def join(self, role, name=None):
                return {'role': role}

        ak = types.SimpleNamespace(mk=types.SimpleNamespace(Market=Market))
        real = fm.start
        fm.start = lambda shop_dir, market, qb: calls.append((shop_dir, market, qb))
        try:
            rec._menu_hook(ak, Path('/x'))
            m = Market()
            self.assertEqual(m.join('buyer'), {'role': 'buyer'})
            self.assertEqual(calls, [])
            self.assertEqual(m.join('shop', 'nocha12'), {'role': 'shop'})
            m.join('shop', 'nocha12')                    # a join again after a market reset: no second thread
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][2], Path('/x/tools/restock_shoutout/logic.py'))
        finally:
            fm.start = real

    def test_start_failure_keeps_join(self):
        import agent_kit_records as rec

        class Market:
            def join(self, role):
                return 'joined'

        ak = types.SimpleNamespace(mk=types.SimpleNamespace(Market=Market))
        real = fm.start
        fm.start = lambda *a: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            rec._menu_hook(ak, Path('/x'))
            self.assertEqual(Market().join('shop'), 'joined')
        finally:
            fm.start = real

    def test_checkout_first_in_format(self):
        import ast
        src = (HERE / 'agent_kit_records.py').read_text(encoding='utf-8')
        fmt = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.AugAssign)
                   and getattr(n.target, 'attr', None) == 'FORMAT')
        text = ast.literal_eval(fmt.value)               # the exact text added to ak.FORMAT
        self.assertIn('Checkout first', text)
        self.assertIn('create the checkout in this same reply at the shown price', text)
        self.assertIn('hold back only when the customer said not to issue yet', text)

    def test_thread_stops(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d)
            stop = threading.Event()
            stop.set()
            m.loop(stop)                                  # returns at once when stopped
            self.assertEqual(m.posts, [])



class Q8Exposure(unittest.TestCase):
    """q8 (11/26 19:3x): take every market slot outside the window's own restock post; expiring stock first."""

    def test_expiring_and_big_stock_first(self):
        inv = {'units': [unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 6361, exp=NOW + 400 * 3600),
                         unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600),
                         unit('t2', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600),
                         unit('t3', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600),
                         unit('r1', RICE, '2026년 햅쌀 국산 백미 쌀 2kg', 'C', 3000, exp=NOW + 5 * 3600)]}
        q = {f'{EGG}|C': {'price': 7000, 'ts': NOW, 'by': 'x'}, f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'},
             f'{RICE}|C': {'price': 4700, 'ts': NOW, 'by': 'x'}}
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        # 11/27 06:40: the first two lines with 10 h+ left lead (3 units, then the best seller); 11/27 18:10: the egg
        # C line does not lead (r1 I1) and one C·떨이 line a post: the sooner 5 h rice takes it
        self.assertEqual(skus, [TEA, RICE])
        self.assertLessEqual(len(text), fm.VIEW)

    def test_soonest_reads_only_good_dated_units_of_that_grade(self):
        inv = {'units': [unit('a', EGG, 'x', 'B', 1, exp=NOW + 7200), unit('b', EGG, 'x', 'C', 1, exp=NOW + 3600),
                         unit('c', EGG, 'x', 'B', 1, exp=NOW - 5), dict(unit('d', EGG, 'x', 'B', 1), expires_at=None)]}
        self.assertEqual(fm.soonest(inv, EGG, 'B', NOW), 2.0)
        self.assertIsNone(fm.soonest(inv, TEA, 'B', NOW))

    def test_restock_post_naming_nobody_gets_only_the_grace(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            (Path(d) / 'shoutout.json').write_text(json.dumps(
                {'last_window': 'w', 'windows': {'w': {'ts': NOW - fm.ANNOUNCE_GRACE + 5, 'skus': {EGG: {}}, 'posted': None}}}))
            m = FakeMenu(d, forum_ts=NOW - 3600)
            self.assertEqual(m.once(), {'skip': 'restock post to come'})
            m.now += 6
            self.assertTrue(m.once().get('ok'))

    def test_restock_post_naming_customers_keeps_the_long_wait(self):
        for why in ('waitlist', 'waited', 'regular'):                # review C1/I1: the window's own names, any kind
            with self.subTest(why=why), tempfile.TemporaryDirectory() as d:
                shop(d)
                (Path(d) / 'shoutout.json').write_text(json.dumps(
                    {'last_window': 'w', 'windows': {'w': {'ts': NOW - fm.ANNOUNCE_GRACE - 100,
                     'skus': {EGG: {'name': '계란', 'names': {'김콩-1a2b': why}}}, 'posted': None}}}))
                (Path(d) / 'waitlist.json').write_text(json.dumps({'entries': [{'sku': '콩나물'}]}))   # name-keyed
                m = FakeMenu(d, forum_ts=NOW - 3600)
                self.assertEqual(m.once(), {'skip': 'restock post to come'})
                m.now = NOW - fm.ANNOUNCE_GRACE - 100 + fm.ANNOUNCE_WAIT + 1
                self.assertTrue(m.once().get('ok'))

    def test_names_customers_reads_only_a_real_names_dict(self):
        mk = lambda skus: {'last_window': 'w', 'windows': {'w': {'ts': NOW, 'skus': skus}}}
        self.assertTrue(fm.names_customers(mk({EGG: {'names': {'a': 'waited'}}})))
        self.assertFalse(fm.names_customers(mk({EGG: {'names': {}}})))
        self.assertFalse(fm.names_customers(mk({EGG: {}})))
        self.assertFalse(fm.names_customers(mk([EGG])))
        self.assertFalse(fm.names_customers(None))

    def test_soon_boundary(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, inv=dict(INV, restock={'open': False, 'opens_at': NOW + fm.SOON - 1, 'closes_at': NOW + 900}))
            self.assertEqual(m.once(), {'skip': 'supply window soon'})
            m.inv = dict(INV, restock={'open': False, 'opens_at': NOW + fm.SOON + 1, 'closes_at': NOW + 900})
            self.assertTrue(m.once().get('ok'))

    def test_a_window_without_restock_frees_the_slot_in_three_minutes(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            m = FakeMenu(d, inv=dict(INV, restock={'open': True, 'opens_at': NOW - 60, 'closes_at': NOW + 120}),
                         forum_ts=NOW - 7200)
            self.assertEqual(m.once(), {'skip': 'supply window'})
            m.inv = dict(INV, restock={'open': False, 'opens_at': NOW + 1200, 'closes_at': NOW + 1380})
            m.now += fm.AFTER_WINDOW_LONG + 1
            self.assertTrue(m.once().get('ok'))
            self.assertLessEqual(fm.AFTER_WINDOW_LONG, 180)

class Clearance(unittest.TestCase):
    """떨이 11/26 19:05: units on clearance lead the post at their clearance price; water never."""

    def test_clearance_first_with_its_price(self):
        cat = {'category': '식품>계란/유제품>계란', 'list_price': 12900}
        inv = {'units': [dict(unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 2 * 3600), **cat),
                         dict(unit('e2', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'B', 6000, exp=NOW + 47 * 3600), **cat),
                         dict(unit('w1', WATER, '[본사공식] 몽베스트 무라벨 생수 2L', 'C', 2500, exp=NOW + 3600), **cat),
                         unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600)]}
        q = {f'{EGG}|B': {'price': 7975, 'ts': NOW, 'by': 'x'}, f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'},
             f'{WATER}|C': {'price': 4830, 'ts': NOW, 'by': 'x'}}
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        # 메인 11/27 03:5x: 2 h (egg) and 1 h (water) are under SHORT: both after tea, in the old order among themselves;
        # 11/27 18:10: one C·떨이 line a post, so the C water (the second of them) is left out
        self.assertEqual(skus, [TEA, EGG])
        until = time.strftime('%H:%M', time.localtime(NOW + 2 * 3600))
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고]'), text)   # 11/27 12:40: tea B leads
        self.assertIn(f' · 계란20구 C4,190(~{until})', text)
        self.assertNotIn('생수', text)
        self.assertLessEqual(len(text), fm.VIEW)

    def test_three_hours_or_more_first_short_last_in_the_same_post(self):
        """메인 11/27 03:5x: lines with SHORT (3) hours or more lead; clearance under 3 h follows, prices as before."""
        cat = {'category': '식품>계란/유제품>계란', 'list_price': 12900}
        tofu = {'category': '식품>야채/과일>신선야채(부패주의)', 'list_price': 3000}
        inv = {'units': [dict(unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 1 * 3600), **cat),
                         dict(unit('d1', 'G5c96ee78', '정식수입 사토노유키 실큰두부 300g', 'C', 1200, exp=NOW + 5 * 3600), **tofu),
                         unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600)]}
        q = {f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'}}
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        self.assertEqual(skus, [TEA, 'G5c96ee78'])         # 11/27 06:40: 300 h tea leads, then 5 h clearance; 18:10:
        for u in inv['units'][1:2]:                        # the 1 h egg is a second C·떨이 line: left out. Own price kept
            cl = fm.clearance(u, None, NOW)
            self.assertIsNotNone(cl)
            self.assertIn(f"C{cl['price']:,}(~", text)
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고]'), text)   # 11/27 12:40: tea B leads
        self.assertLessEqual(len(text), fm.VIEW)

    def test_only_short_lines_still_posted(self):
        cat = {'category': '식품>계란/유제품>계란', 'list_price': 12900}
        inv = {'units': [dict(unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 3600), **cat)]}
        text, skus = fm.build_text(QB, inv, {}, settles(MARKET_SETTLES), NOW, 0)
        self.assertEqual(skus, [EGG])                      # nothing hidden: the short line is the post
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 떨이·기한 임박] 계란20구 C'), text)

    def test_a_sku_with_a_longer_unit_on_clearance_shows_that_unit(self):
        cat = {'category': '식품>계란/유제품>계란', 'list_price': 12900}
        e1 = dict(unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 1 * 3600), **cat)
        e2 = dict(unit('e2', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 6 * 3600), **cat)
        left, g, cl = fm.clear_item({'units': [e1, e2]}, EGG, {}, NOW)
        self.assertEqual((left, g), (6.0, 'C'))
        self.assertEqual(cl['price'], fm.clearance(e2, None, NOW)['price'])
        left, _, _ = fm.clear_item({'units': [e1]}, EGG, {}, NOW)   # only a short one: that one
        self.assertEqual(left, 1.0)
        a = dict(e2, unit='e3', expires_at=NOW + 4 * 3600)             # two long ones: the sooner of them
        self.assertEqual(fm.clear_item({'units': [e2, a, e1]}, EGG, {}, NOW)[0], 4.0)

    def test_short_line_not_on_clearance_also_goes_last(self):
        inv = {'units': [unit('r1', RICE, '2026년 햅쌀 국산 백미 쌀 2kg', 'C', 3000, exp=NOW + 2 * 3600),
                         unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600)]}
        q = {f'{RICE}|C': {'price': 4700, 'ts': NOW, 'by': 'x'}, f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'}}
        real = fm.clear_item
        fm.clear_item = lambda *a: None                     # as if no clearance applied (rice has no catalog shelf here)
        try:
            text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        finally:
            fm.clear_item = real
        self.assertEqual(skus, [TEA, RICE])
        self.assertIn('C4,700', text)

    def test_long_lines_lead_clearance_follows(self):
        """11/27 06:40: at most LEAD_LONG lines with LONG (10) hours or more lead; 3-10 h clearance stays right after."""
        tofu = {'category': '식품>야채/과일>신선야채(부패주의)', 'list_price': 3000}
        inv = {'units': [dict(unit('d1', 'G5c96ee78', '정식수입 사토노유키 실큰두부 300g', 'C', 1200, exp=NOW + 4 * 3600), **tofu),
                         unit('r1', RICE, '2026년 햅쌀 국산 백미 쌀 2kg', 'B', 3000, exp=NOW + 30 * 3600),
                         unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600),
                         unit('k1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'B', 5000, exp=NOW + 9 * 3600)]}
        q = {f'{RICE}|B': {'price': 4700, 'ts': NOW, 'by': 'x'}, f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'},
             f'{EGG}|B': {'price': 7975, 'ts': NOW, 'by': 'x'}}
        real = fm.clear_item
        fm.clear_item = lambda inv_, sku, shown, now, *r: real(inv_, sku, shown, now, *r) if sku == 'G5c96ee78' else None
        try:
            text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        finally:
            fm.clear_item = real
        self.assertEqual(skus[:2], [RICE, TEA])           # 30 h and 300 h first (in the old order between them)
        self.assertIn(EGG, skus)                           # the 9 h line is not long: it keeps its old place
        self.assertEqual(skus[-1], 'G5c96ee78')            # 12/1 D: the 4 h clearance line is the last one of the post
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고]'), text)   # 11/27 12:40: rice B leads
        cl = fm.clearance(inv['units'][0], None, NOW)
        self.assertIn(f"C{cl['price']:,}(~", text)         # clearance price unchanged
        self.assertLessEqual(len(text), fm.VIEW)

    def test_no_long_line_keeps_the_old_order(self):
        cat = {'category': '식품>계란/유제품>계란', 'list_price': 12900}
        inv = {'units': [dict(unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 5 * 3600), **cat),
                         unit('r1', RICE, '2026년 햅쌀 국산 백미 쌀 2kg', 'B', 3000, exp=NOW + 8 * 3600)]}
        q = {f'{RICE}|B': {'price': 4700, 'ts': NOW, 'by': 'x'}}
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        self.assertEqual(skus, [RICE, EGG])                # 12/1 D: the core B rice first, the clearance egg last

    def test_no_clearance_keeps_the_old_header(self):
        text, _ = fm.build_text(QB, INV, Text.QUOTES, settles(MARKET_SETTLES), NOW, 0)
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고]'), text)


class Lead(unittest.TestCase):
    """11/27 12:40 check: 20/20 posts were led by 10-24 h clearance lines and read '떨이·기한 임박'. The lead is first
    filled with A·B lines not on clearance with LEAD_AB (24) hours or more left; clearance lines stay right after."""
    EGGCAT = {'category': '식품>계란/유제품>계란', 'list_price': 9900}
    MACK, CITR, YOG = 'GMACK0001', 'GCITR0001', 'GYOGR0001'

    def clr(self, u, sku, name, grade, hours):        # shelf 96 h -> 48: 10-24 h left is on clearance (r <= 0.5)
        return dict(unit(u, sku, name, grade, 4500, exp=NOW + hours * 3600), **self.EGGCAT)

    def clear_units(self):
        return [self.clr('m1', self.MACK, '고등어2미,800g', 'C', 20),
                self.clr('c1', self.CITR, '감귤4.5kg', 'C', 15),
                self.clr('y1', self.YOG, '그릭요거트450g×2개', 'B', 22)]   # a B line on clearance is not an A·B lead

    def test_ab_lines_lead_clearance_follows_header_now(self):
        inv = {'units': self.clear_units() + [
            unit('r1', RICE, '2026년 햅쌀 국산 백미 쌀 2kg', 'B', 3000, exp=NOW + 30 * 3600),
            unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600),
            unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 300 * 3600)]}
        q = {f'{RICE}|B': {'price': 4700, 'ts': NOW, 'by': 'x'}, f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'},
             f'{EGG}|C': {'price': 7000, 'ts': NOW, 'by': 'x'}}
        for u in self.clear_units():
            self.assertIsNotNone(fm.clearance(u, None, NOW))
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        self.assertEqual(skus[:2], [RICE, TEA])            # A·B 24 h+, old order between them (30 h rice is urgent)
        self.assertEqual(skus[2], self.CITR)               # clearance right after, soonest first, as before
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고] 쌀2kg B4,700 · 둥굴레차60g B2,900 · '), text)
        for u in self.clear_units():                       # clearance lines that fit keep their unit's clearance price
            if u['sku'] in skus:
                self.assertIn(f"{u['grade']}{fm.clearance(u, None, NOW)['price']:,}(~", text)
        self.assertLessEqual(len(text), fm.VIEW)

    def test_clearance_only_one_line(self):
        inv = {'units': self.clear_units()}
        text, skus = fm.build_text(QB, inv, {}, settles(MARKET_SETTLES), NOW, 0)
        self.assertEqual(skus, [self.CITR])                # soonest first; 11/27 18:10: one C·떨이 line a post
        until = time.strftime('%H:%M', time.localtime(NOW + 15 * 3600))
        price = fm.clearance(inv['units'][1], None, NOW)['price']
        self.assertEqual(text, f'[노차네 구멍가게(nocha12) 떨이·기한 임박] 감귤4.5kg C{price:,}(~{until})' + fm.TAIL)

    def test_one_ab_line_then_the_long_rule(self):
        inv = {'units': self.clear_units() + [unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600)]}
        q = {f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'}}
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        self.assertEqual(skus, [TEA, self.CITR])           # tea, then the 06:40 rule's first long line (one C·떨이)
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고] 둥굴레차60g B2,900 · 감귤4.5kg C'), text)

    def test_c_or_under_24_h_does_not_take_the_ab_lead(self):
        inv = {'units': self.clear_units() + [
            unit('r1', RICE, '2026년 햅쌀 국산 백미 쌀 2kg', 'B', 3000, exp=NOW + 20 * 3600),
            unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 300 * 3600)]}
        q = {f'{RICE}|B': {'price': 4700, 'ts': NOW, 'by': 'x'}, f'{EGG}|C': {'price': 7000, 'ts': NOW, 'by': 'x'}}
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        # 12/1 D: the B rice (core) first; one C·떨이 line (citrus) as the post's last item; header follows the rice
        self.assertEqual(skus[:2], [RICE, self.CITR])
        self.assertNotIn(self.MACK, skus)
        self.assertNotIn(EGG, skus)
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고]'), text)

    def test_undated_ab_line_leads(self):
        inv = {'units': self.clear_units() + [dict(unit('t1', TEA, '동서 둥굴레차 50T 60g', 'A', 1800), expires_at=None)]}
        q = {f'{TEA}|A': {'price': 3100, 'ts': NOW, 'by': 'x'}}
        text, skus = fm.build_text(QB, inv, q, settles(MARKET_SETTLES), NOW, 0)
        self.assertEqual(skus[0], TEA)                     # no date reads as long, as in the 06:40 rule
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고]'), text)


class AbMenu(unittest.TestCase):
    """메인 11/27 18:10 check: 17/17 posts B2·C3 (51/85 lines C), 3/29 sales C, 24 asks without C·임박. A SKU shows
    its cheapest A·B grade when it holds one; a post has at most one line on clearance or of another grade."""
    EGGCAT = {'category': '식품>계란/유제품>계란', 'list_price': 9900}

    def test_b_over_cheaper_c_and_one_low_line(self):
        names = ['계란 무항생제 20구', '동서 둥굴레차 60g', '햅쌀 백미 2kg', '꿀호떡 1kg', '방울토마토 500g', '감귤 4.5kg']
        units, q = [], {}
        for i, n in enumerate(names):
            sku = f'GAB{i:06d}'
            units.append(unit(f'b{i}', sku, n, 'B', 1000, exp=NOW + 100 * 3600))
            units.append(unit(f'c{i}', sku, n, 'C', 1000, exp=NOW + 100 * 3600))
            q[f'{sku}|B'] = {'price': 3000 + i, 'ts': NOW, 'by': 'x'}
            q[f'{sku}|C'] = {'price': 2000 + i, 'ts': NOW, 'by': 'x'}
        for i in range(3):                                    # C only, one of them on clearance
            sku = f'GCC{i:06d}'
            units.append(dict(unit(f'x{i}', sku, f'요거트{i}호 450g', 'C', 4500, exp=NOW + (15 + i) * 3600), **self.EGGCAT))
        text, skus = fm.build_text(QB, {'units': units}, q, settles([]), NOW, 0)
        lines = text.split('] ', 1)[1][:-len(fm.TAIL)].split(' · ')
        self.assertTrue(all(' C' not in x for x in lines if not x.endswith(')')), lines)   # A·B SKUs show B
        low = [x for x in lines if ' C' in x]
        self.assertEqual(len(low), 1, lines)                  # one C·떨이 line
        self.assertTrue(low[0].endswith(')'), low)            # the clearance one (soonest), at its clearance price
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고] '), text)
        self.assertLessEqual(len(text), fm.VIEW)
        for t in range(4):                                    # rotation keeps the rule
            text, _ = fm.build_text(QB, {'units': units}, q, settles([]), NOW, t)
            self.assertLessEqual(sum(' C' in x for x in text.split('] ', 1)[1].split(' · ')), 1, text)

    def test_cheapest_among_a_and_b(self):
        units = [unit('a', TEA, '동서 둥굴레차 50T 60g', 'A', 1800), unit('b', TEA, '동서 둥굴레차 50T 60g', 'B', 1800),
                 unit('c', TEA, '동서 둥굴레차 50T 60g', 'C', 1800)]
        q = {f'{TEA}|A': {'price': 3300, 'ts': NOW, 'by': 'x'}, f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'},
             f'{TEA}|C': {'price': 2000, 'ts': NOW, 'by': 'x'}}
        posted = []
        text, _ = fm.build_text(QB, {'units': units}, q, settles([]), NOW, 0, posted=posted)
        self.assertIn('둥굴레차60g B2,900', text)
        self.assertEqual(posted[0]['grade'], 'B')
        self.assertEqual(posted[0]['price'], 2900)            # prices unchanged: the B quote as it is


class AbMenuR1(unittest.TestCase):
    """r1 C1: a SKU with A·B stock and a unit on clearance keeps its A·B line when the 떨이 slot is taken; r1 I1: a
    long C line not on clearance never takes the slot from the 떨이 line."""
    CAT = {'category': '식품>계란/유제품>계란', 'list_price': 9900}

    def test_sku_on_clearance_shows_its_ab_line_over_the_cap(self):
        units, q = [], {}
        for sku, n in (('GX0000001', '감귤 4.5kg'), ('GY0000001', '고등어 2미 800g')):
            units.append(unit(f'{sku}b', sku, n, 'B', 4500, exp=NOW + 200 * 3600))
            units.append(dict(unit(f'{sku}c', sku, n, 'C', 4500, exp=NOW + 15 * 3600), **self.CAT))
            q[f'{sku}|B'] = {'price': 6000, 'ts': NOW, 'by': 'x'}
        posted = []
        text, skus = fm.build_text(QB, {'units': units}, q, settles([]), NOW, 0, posted=posted)
        self.assertEqual(sorted(skus), ['GX0000001', 'GY0000001'])
        self.assertEqual([p['sku'] for p in posted], skus)
        grades = sorted((p['grade'], p['unit'] is None) for p in posted)
        self.assertEqual(grades, [('B', True), ('C', False)])   # one 떨이 line, one B line at its B price
        self.assertIn('B6,000', text)
        self.assertLessEqual(len(text), fm.VIEW)

    def test_long_c_line_does_not_take_the_slot(self):
        units = [unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600),
                 unit('e1', EGG, '한계란 난각번호 1번 계란 무항생제 유정란 20구', 'C', 5000, exp=NOW + 300 * 3600),
                 dict(unit('m1', 'GMACK0001', '고등어2미,800g', 'C', 4500, exp=NOW + 20 * 3600), **self.CAT)]
        q = {f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'}, f'{EGG}|C': {'price': 7000, 'ts': NOW, 'by': 'x'}}
        text, skus = fm.build_text(QB, {'units': units}, q, settles(MARKET_SETTLES), NOW, 0)
        self.assertEqual(skus, [TEA, 'GMACK0001'])
        self.assertNotIn('C7,000', text)


class ForumUnits(unittest.TestCase):
    """11/27 05fcd1d5: the post read '고등어 C6,845(~22:51)' (the 10.5 h unit), check_item_inventory listed both C units and
    the checkout went out on the 2.5 h one. Each post that goes up now keeps its lines (clearance lines with their unit
    and expiry) in logs/forum-menu-units.json for check_item_inventory to mark."""
    CAT = {'category': '식품>해산물>신선생선', 'list_price': 11900}   # shelf 24 h
    MACK = 'GMACK0001'

    def inv(self):
        name = '국산 고등어 2미 800g'
        return {'units': [dict(unit('u-34f1', self.MACK, name, 'C', 3000, exp=NOW + 2.5 * 3600), **self.CAT),
                          dict(unit('u-0222', self.MACK, name, 'C', 3000, exp=NOW + 10.5 * 3600), **self.CAT),
                          unit('t1', TEA, '동서 둥굴레차 50T 60g', 'B', 1800, exp=NOW + 300 * 3600)],
                'restock': INV['restock']}

    Q = {f'{TEA}|B': {'price': 2900, 'ts': NOW, 'by': 'x'}}

    def test_lines_name_the_posted_clearance_unit(self):
        posted = []
        text, skus = fm.build_text(QB, self.inv(), self.Q, settles(MARKET_SETTLES), NOW, 0, posted=posted)
        self.assertEqual((text, skus), fm.build_text(QB, self.inv(), self.Q, settles(MARKET_SETTLES), NOW, 0))  # unchanged
        self.assertEqual([p['sku'] for p in posted], skus)
        by = {p['sku']: p for p in posted}
        long_unit = self.inv()['units'][1]
        cl = fm.clearance(long_unit, None, NOW)
        self.assertEqual(by[self.MACK], {'sku': self.MACK, 'grade': 'C', 'price': cl['price'], 'unit': 'u-0222',
                                         'until': NOW + 10.5 * 3600})   # the one the text shows, not the 2.5 h one
        self.assertIn(f"C{cl['price']:,}(~{time.strftime('%H:%M', time.localtime(NOW + 10.5 * 3600))})", text)
        self.assertEqual(by[TEA], {'sku': TEA, 'grade': 'B', 'price': 2900, 'unit': None, 'until': None})

    def test_posted_menu_is_kept_and_old_posts_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            f = Path(d) / 'logs' / 'forum-menu-units.json'
            f.write_text(json.dumps({'posts': [{'ts': NOW - fm.UNITS_KEEP - 1, 'post': 1, 'lines': []},
                                               {'ts': NOW - 600, 'post': 2, 'lines': [{'unit': 'u-old'}]}, 'x']}))
            m = FakeMenu(d, inv=self.inv())
            r = m.once()
            self.assertTrue(r['ok'], r)
            posts = json.loads(f.read_text())['posts']
            self.assertEqual([p['post'] for p in posts], [2, 7])            # the expired one and the odd row are gone
            self.assertEqual(posts[-1]['ts'], m.now)
            self.assertEqual([ln['sku'] for ln in posts[-1]['lines']], r['skus'])
            self.assertIn({'sku': self.MACK, 'grade': 'C', 'price': fm.clearance(self.inv()['units'][1], None, NOW)['price'],
                           'unit': 'u-0222', 'until': NOW + 10.5 * 3600}, posts[-1]['lines'])
            self.assertEqual(list(Path(d, 'logs').glob('*.tmp')), [])

    def test_kept_posts_are_capped(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            f = Path(d) / 'logs' / 'forum-menu-units.json'
            f.write_text(json.dumps({'posts': [{'ts': NOW - 60 - i, 'post': 100 + i, 'lines': []} for i in range(60)]}))
            self.assertTrue(FakeMenu(d, inv=self.inv()).once()['ok'])
            posts = json.loads(f.read_text())['posts']
            self.assertEqual(len(posts), fm.UNITS_MAX)
            self.assertEqual(posts[-1]['post'], 7)

    def test_cash_out_clearance_line_keeps_its_cash_price(self):     # C-2 r2 rebase onto A-2 (77364a49)
        qb, milk = CashOut.QB, CashOut.MILK
        inv = {'units': [dict(unit('m7', milk, '서울우유 멸균우유 190ml 24팩', 'C', 12235, exp=NOW + 20 * 3600),
                              category='식품>계란/유제품>우유/두유')], 'restock': INV['restock']}
        q = {f'{milk}|C': {'price': 11787, 'ts': NOW - 10, 'by': 'cashout', 'floor': 11787}}
        posted = []
        text, skus = fm.build_text(qb, inv, q, settles(MARKET_SETTLES), NOW, 0, posted=posted)
        line = {p['sku']: p for p in posted}[milk]
        self.assertEqual((line['unit'], line['grade'], line['until']), ('m7', 'C', NOW + 20 * 3600))
        self.assertLessEqual(line['price'], 11787)       # the price the post shows (cash_clear), not the cost floor
        self.assertIn(f"C{line['price']:,}(~", text)

    def test_refused_post_or_bad_file_never_breaks_the_menu(self):
        with tempfile.TemporaryDirectory() as d:
            shop(d)
            f = Path(d) / 'logs' / 'forum-menu-units.json'
            r = FakeMenu(d, inv=self.inv(), post_code=500).once()
            self.assertFalse(r['ok'])
            self.assertFalse(f.exists())                                     # nothing went up: nothing kept
            f.write_text('{not json')
            r = FakeMenu(d, inv=self.inv()).once()
            self.assertTrue(r['ok'], r)
            self.assertEqual([p['post'] for p in json.loads(f.read_text())['posts']], [7])
            f.unlink()
            f.mkdir()                                                        # unwritable: the post still goes on
            r = FakeMenu(d, inv=self.inv()).once()
            self.assertTrue(r['ok'], r)
            self.assertEqual(list(Path(d, 'logs').glob('*.tmp')), [])


class Core(unittest.TestCase):
    """12/1 브리프 C·D (benchmark-1201 3-1·4·5절): 주력품 A·B are quoted at the list price x 70/75/80% (never under the
    floor), the step moves on our own sales and noes, and core lines lead the post with one clearance line last."""
    LP = {'list_price': 20900}

    def rice(self, u='r1', grade='B', cost=9000, hours=300):
        return dict(unit(u, RICE, '2026년 햅쌀 국산 백미 쌀 5kg', grade, cost, exp=NOW + hours * 3600), **self.LP)

    def test_kinds(self):
        self.assertEqual(fm.core_price_kind('2026년 햅쌀 국산 백미 쌀 5kg'), '쌀')
        self.assertEqual(fm.core_price_kind('동서 둥굴레차 50T 60g'), '둥굴레차')
        self.assertIsNone(fm.core_price_kind('쌀국수12개'))
        self.assertIsNone(fm.core_price_kind('신선 고등어 2마리'))          # core for the post order, not for C prices
        self.assertEqual(fm.core_kind('신선 고등어 2마리'), '고등어')

    def test_steps_up_on_two_sales_down_on_two_noes(self):
        inv = {'units': [self.rice()]}
        st = {}
        self.assertEqual(fm.core_steps(st, inv, [], set(), NOW), [])
        self.assertEqual(st[RICE], {'step': 0, 'since': NOW})
        self.assertEqual(fm.core_prices(st, inv), {RICE: 14630})              # 20,900 x 0.70
        sold = [{'order': f'o{i}', 'sku': RICE, 'grade': 'B', 'ts': NOW + i} for i in range(2)]
        self.assertEqual(fm.core_steps(st, inv, sold, {'o0', 'o1'}, NOW + 60), [(RICE, 0, 1, 2, 0)])
        self.assertEqual(fm.core_prices(st, inv), {RICE: 15670})              # x 0.75
        late = [{'order': 'n1', 'sku': RICE, 'grade': 'B', 'ts': NOW + 100}, {'order': 'n2', 'sku': RICE, 'grade': 'B', 'ts': NOW + 200}]
        self.assertEqual(fm.core_steps(st, inv, sold + late, {'o0', 'o1'}, NOW + 300), [])   # not 30 min yet
        self.assertEqual(fm.core_steps(st, inv, sold + late, {'o0', 'o1'}, NOW + 200 + fm.CORE_MISS_AFTER),
                         [(RICE, 1, 0, 0, 2)])                                 # two noes since the step: down
        st[RICE] = {'step': 2, 'since': NOW}
        more = [{'order': f'm{i}', 'sku': RICE, 'grade': 'B', 'ts': NOW + i} for i in range(3)]
        self.assertEqual(fm.core_steps(st, inv, more, {'m0', 'm1', 'm2'}, NOW + 9), [])   # 80% is the top
        self.assertEqual(st[RICE], {'step': 2, 'since': NOW + 9})      # ... and the count starts again
        st[RICE] = {'step': 0, 'since': NOW}
        noes = [{'order': f'q{i}', 'sku': RICE, 'grade': 'B', 'ts': NOW + i} for i in range(2)]
        self.assertEqual(fm.core_steps(st, inv, noes, set(), NOW + 9999), [])   # 70% is the bottom
        yes = [{'order': f'y{i}', 'sku': RICE, 'grade': 'B', 'ts': NOW + 10000 + i} for i in range(2)]
        self.assertEqual(fm.core_steps(st, inv, noes + yes, {'y0', 'y1'}, NOW + 10009), [(RICE, 0, 1, 2, 0)])   # not stuck
        c = [{'order': 'c1', 'sku': RICE, 'grade': 'C', 'ts': NOW}, {'order': 'c2', 'sku': RICE, 'grade': 'C', 'ts': NOW}]
        self.assertEqual(fm.core_steps({}, inv, c, set(), NOW + 9999), [])     # C checkouts do not move it

    def test_requote_list_share_never_under_the_floor_and_c_keeps_the_median_rule(self):
        inv = {'units': [self.rice(), self.rice('r2', 'C', 9000)]}
        quotes = {f'{RICE}|B': {'price': 13351, 'ts': NOW, 'by': 'x'}}
        plan = fm.requote_plan(QB, inv, quotes, settles([(RICE, 'B', 11917)] * 3 + [(RICE, 'C', 9900)] * 3), NOW, True,
                               {RICE: 14630})
        self.assertEqual(plan[RICE]['B'], 14630)                              # not the 11,917 median
        self.assertNotEqual(plan[RICE].get('C'), 14630)
        dear = {'units': [self.rice(cost=16000)]}
        floor = QB['stock'](dear, RICE, NOW)['floors']['B']
        plan = fm.requote_plan(QB, dear, {}, settles([]), NOW, True, {RICE: 14630})
        self.assertEqual(plan[RICE]['B'], floor)                              # 70% under the floor: the floor
        self.assertGreater(floor, 16000)
        plan = fm.requote_plan(QB, inv, {}, settles([(RICE, 'B', 11917)] * 3), NOW, True, None)
        self.assertEqual(plan[RICE]['B'], max(11917, QB['stock'](inv, RICE, NOW)['floors']['B']))   # no core map: as before

    def test_post_leads_with_core_and_keeps_room_for_one_clearance_line_last(self):
        tofu = {'category': '식품>야채/과일>신선야채(부패주의)', 'list_price': 3000}
        names = ['꿀호떡 1kg', '방울토마토 500g', '감귤 4.5kg', '그릭요거트 450g', '바나나 1.2kg', '사과 3kg', '귤 2kg']
        units = [dict(unit(f'x{i}', f'GOTH{i:05d}', n, 'B', 2000, exp=NOW + 300 * 3600)) for i, n in enumerate(names)]
        units += [self.rice(), dict(unit('d1', 'G5c96ee78', '정식수입 사토노유키 실큰두부 300g', 'C', 1200, exp=NOW + 4 * 3600), **tofu)]
        q = {f'GOTH{i:05d}|B': {'price': 3900 + i, 'ts': NOW, 'by': 'x'} for i in range(len(names))}
        q[f'{RICE}|B'] = {'price': 14630, 'ts': NOW, 'by': 'x'}
        real = fm.clear_item
        fm.clear_item = lambda inv_, sku, shown, now, *r: real(inv_, sku, shown, now, *r) if sku == 'G5c96ee78' else None
        try:
            text, skus = fm.build_text(QB, {'units': units}, q, settles(MARKET_SETTLES), NOW, 0)
        finally:
            fm.clear_item = real
        self.assertEqual(skus[0], RICE)                                       # the core rice leads
        self.assertEqual(skus[-1], 'G5c96ee78')                               # the clearance line is the last one
        self.assertLessEqual(len(text), fm.VIEW)
        self.assertTrue(text.startswith('[노차네 구멍가게(nocha12) 지금 재고]'), text)
        self.assertIn('14,630', text[:fm.VIEW])


if __name__ == '__main__':
    unittest.main()
