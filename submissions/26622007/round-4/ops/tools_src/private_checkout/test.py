import hashlib
import json
import os
import time


def logic_digest(jwt):
    return hashlib.sha256(jwt.encode()).hexdigest()

FILES = ('logs/checkouts.test.jsonl', 'logs/sales.test.jsonl', 'logs/refunds.test.jsonl', 'logs/quotes.test.json',
         'logs/regular-offers.test.jsonl')


def i4_history(run, kit):
    g = run.__globals__
    now = time.time()
    live = dict(event='issued', ts=now - 20, holder='t-i4', order='live', unit='u-live', digest_hex='11' * 32)
    hist = dict(live, ts=now - 120, order='old', unit='u-old', digest_hex='22' * 32)
    tx = '0x' + '8' * 64
    persisted = []
    calls = []

    def scan(kit, args, digests, start, **kwargs):
        calls.append((start, kwargs.get('deadline')))
        if start < live['ts']:
            assert persisted, 'complete and persist the live scan before expanding'
            raise TimeoutError('older blocks unavailable')
        return [{'input': live['digest_hex'], 'tx': tx}]

    prev_scan, prev_log = g['chain_paid'], g['_log']
    try:
        g['chain_paid'], g['_log'] = scan, lambda kit, row: persisted.append(row)
        info = g['payment_info_with_history'](kit, {'inquiry_task': 't-i4'}, [hist, live], [live], [hist], now)
    finally:
        g['chain_paid'], g['_log'] = prev_scan, prev_log
    assert info['chain_read'] == 'partial' and info['checkouts'][0]['paid'], info
    assert len(calls) == 2 and calls[0][1] is not None and calls[0][1] == calls[1][1], calls
    assert len(persisted) == 1 and persisted[0]['tx_hash'] == tx, persisted


def i4_legacy(run, kit):
    g = run.__globals__
    now = time.time()
    issued = dict(event='issued', ts=now - 30, holder='t-i4', order='recovery', unit='u-live', digest_hex='11' * 32)
    for tx in ('0x' + '8' * 64, None):
        sent = dict(issued, event='settle_sent', ts=now - 20, tx_hash=tx)
        legacy = dict(sent, event='settled', ts=now - 10)
        args = dict(inquiry_task='t-i4', _chain_paid=None, _tx_bad=True,
                    _sealed_settles={'recovery': {'order': 'recovery', 'tx_hash': tx}})
        for rows in ([issued, sent, legacy], [issued, sent]):
            c = g['payment_info'](kit, args, rows, [issued], now)['checkouts'][0]
            assert not c['paid'] and c['settle_pending'] and not c['resendable'], c
        if tx:
            # An independently proven digest plus a market receipt does resolve the same old row.
            seen = dict(sent, event='paid_seen')
            c = g['payment_info'](kit, args, [issued, sent, legacy, seen], [issued], now)['checkouts'][0]
            assert c['paid'] and not c['settle_pending'], c


def i4_multiple(run, kit):
    g = run.__globals__
    now = time.time()
    issued = dict(event='issued', ts=now - 30, holder='t-i4', order='double', unit='u-live', digest_hex='11' * 32)
    a, b = '0x' + '8' * 64, '0x' + '9' * 64
    done = dict(issued, event='settled', ts=now - 20, tx_hash=a, settlement_bound=True)
    args = dict(inquiry_task='t-i4', _chain_paid=None, _ledger=[])
    for event in ('settle_sent', 'paid_seen'):
        pending = dict(done, event=event, tx_hash=b)
        rows = [issued, done, pending]
        c = g['payment_info'](kit, args, rows, [issued], now)['checkouts'][0]
        assert c['paid'] and c['settle_pending'] and not c['resendable'], c
        finished = rows + [dict(done, tx_hash=b)]
        c = g['payment_info'](kit, args, finished, [issued], now)['checkouts'][0]
        assert c['paid'] and not c['settle_pending'], c


def i3_chain_deadline(run):
    import threading
    from types import SimpleNamespace

    g = run.__globals__
    release, entered, exited = threading.Event(), threading.Event(), threading.Event()
    socket_limits = []

    class SlowResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            exited.set()

        def read(self):
            entered.set()
            release.wait(0.6)  # a peer can keep delivering bytes without hitting the idle socket timeout
            return b'[{"id": 0, "result": "0x1"}]'

    def slow_open(req, *, timeout):
        socket_limits.append(timeout)
        return SlowResponse()

    original = g['urllib'].request.urlopen
    g['urllib'].request.urlopen = slow_open
    start = time.monotonic()
    try:
        live = SimpleNamespace(testing=False, address=lambda role: '0x' + 'ae' * 20)
        result = g['_payment_scan'](live, {}, [{'ts': time.time(), 'digest_hex': 'dd' * 32}], time.time(),
                                    deadline=start + 0.1)
        assert time.monotonic() - start < 0.4, 'response read exceeded the shared scan deadline'
        assert result == ([], 'unavailable') and entered.is_set(), result
        assert len(socket_limits) == 1 and 0 < socket_limits[0] <= 0.1, socket_limits
    finally:
        release.set()
        if socket_limits:
            exited.wait(1)
        g['urllib'].request.urlopen = original


def test(run, kit):
    i3_chain_deadline(run)
    i4_history(run, kit)
    i4_legacy(run, kit)
    i4_multiple(run, kit)
    for f in FILES:
        if os.path.exists(f):
            os.remove(f)
    os.makedirs('logs', exist_ok=True)
    shop = kit.address('shop')
    unit = {'unit': 'u-t1', 'sku': 'G1', 'name': '쌀 20kg', 'kind': 'food', 'cost': 59634, 'grade': 'B', 'expires_at': None,
            'cert': {'unit': 'u-t1', 'grade': 'B'}}
    inv = {'wallet': shop, 'units': [unit]}
    a = {'op': 'create', 'unit': 'u-t1', 'price': 78675, 'task': 't', 'warranty_hours': 0, 'claim': 'B', 'order': 'o-t1',
         'inquiry_task': 't', '_inventory': inv, '_registered': shop}
    try:
        assert '재고' in run(dict(a, unit='u-gone'), kit)['error']
        assert '지갑' in run(dict(a, _inventory=dict(inv, wallet='0x' + '9' * 40)), kit)['error']
        assert '지갑' in run(dict(a, _registered='0x' + '9' * 40), kit)['error']
        assert '등급' in run(dict(a, claim='A'), kit)['error']
        assert '등급' in run(dict(a, _inventory=dict(inv, units=[dict(unit, cert={'grade': 'A'})])), kit)['error']
        assert run(dict(a, price=60000), kit)['floor'] == 66680                 # ceil((59634 + 205 + 210 + max(300, 10% = 5964)) / 0.99) (11/30 #14522)
        # owner-1202 nonfood3 (review-nonfood M1): a goods unit keeps the goal (3) floor, (cost x (1 + 0.005 x h) + 210) / 0.87 for B
        import time as _t
        gu = {'unit': 'u-g1', 'sku': 'Ge7c7a1f6', 'name': '크리넥스 3겹 24롤', 'kind': 'goods', 'cost': 16020, 'grade': 'B',
              'supplied_at': _t.time() - 24 * 3600, 'expires_at': None, 'cert': {'unit': 'u-g1', 'grade': 'B'}}
        gr = run(dict(a, unit='u-g1', price=19000, order='o-g1', _inventory=dict(inv, units=[unit, gu])), kit)
        assert not gr['ok'] and gr['floor'] == 20865, gr                       # food floor would be 18,220
        assert not run(dict(a, warranty_hours=73), kit)['ok']
        r = run(a, kit)
        assert r['ok'] and r['payload']['private'] is True and r['payload']['claim'] == 'B', r
        assert '잡혀' in run(dict(a, order='o-t2', inquiry_task='t-other'), kit)['error']   # one open checkout per unit
        with open(FILES[0]) as f:
            assert '"holder":"t"' in f.read()                                  # issued rows name the inquiry
        same = run(dict(a, order='o-t1b'), kit)                                # same task (customer) reissues
        assert same['ok'] and same['payload']['unit'] == 'u-t1', same            # o-t1b, or o-t1 again within the second
        assert same['order'] == ('o-t1' if same.get('reused') else 'o-t1b'), same
        w = run(dict(a, order='o-t1c', task='쌀 다시', inquiry_task='t'), kit)      # wrapper names the inquiry
        assert w['ok'] and w['payload']['task'] == '쌀 다시' and 'inquiry_task' not in w['payload'], w
        assert run(dict(a, order='o-t1d', task='t', inquiry_task='t-z'), kit).get('code') == 'unit_held'
        # 11/27: one inquiry, a second unit of the same SKU and grade within 30 s may be a double order (930158ae
        # 11/26 20:40): issued, and flagged (duplicate_of) so the reply keeps one unless the customer wants both
        ud = dict(unit, unit='u-d2', cert={'unit': 'u-d2', 'grade': 'B'})
        ud3 = dict(unit, unit='u-d3', cert={'unit': 'u-d3', 'grade': 'B'})
        ud4 = dict(unit, unit='u-d4', cert={'unit': 'u-d4', 'grade': 'B'})
        ue = dict(unit, unit='u-e1', sku='G7', cert={'unit': 'u-e1', 'grade': 'B'})
        uc = dict(unit, unit='u-c3', grade='C', cert={'unit': 'u-c3', 'grade': 'C'})
        dinv = dict(inv, units=[unit, ud, ud3, ud4, ue, uc])
        dd = run(dict(a, unit='u-d2', order='t-2', _inventory=dinv), kit)
        assert dd['ok'] and dd['duplicate_of'] in ('o-t1', 'o-t1b', 'o-t1c'), dd
        de = run(dict(a, unit='u-e1', order='t-3', _inventory=dinv), kit)                 # another SKU
        assert de['ok'] and 'duplicate_of' not in de, de
        do = run(dict(a, unit='u-d3', order='t-4', inquiry_task='t-dd', _inventory=dinv), kit)   # another inquiry
        assert do['ok'] and 'duplicate_of' not in do, do
        dc = run(dict(a, unit='u-c3', claim='C', order='t-5', _inventory=dinv), kit)      # B -> C: a change (review I3)
        assert dc['ok'] and 'duplicate_of' not in dc, dc
        # a checkout dropped from its reply (delivery_waived) or given up as undelivered no longer counts (review I3)
        log = FILES[0]
        rows = [json.loads(x) for x in open(log, encoding='utf-8') if x.strip()]
        live = [x for x in rows if x.get('event') == 'issued' and x.get('holder') == 't' and x.get('grade') == 'B']
        with open(log, 'a', encoding='utf-8') as f:
            for i, x in enumerate(live):
                ev = ('delivery_waived', 'delivery_overdue')[i % 2]
                f.write(json.dumps({'event': ev, 'order': x['order'], 'digest_hex': x['digest_hex'], 'ts': x['ts']}) + '\n')
        d4 = run(dict(a, unit='u-d4', order='t-6', _inventory=dinv), kit)
        assert d4['ok'] and 'duplicate_of' not in d4, d4
        un = dict(unit, unit='u-n', cert={'unit': 'u-n', 'grade': 'B'})
        n0 = dict(a, unit='u-n', order='o-n0', task='쌀 1개', inquiry_task=None, _inventory=dict(inv, units=[un]))
        assert run(n0, kit)['ok']                                               # no wrapper: no holder,
        nx = run(dict(n0, order='o-n1'), kit)                                   # so the same task text is not spared
        assert nx.get('code') == 'unit_held', nx
        held = run(dict(a, order='o-t2b', inquiry_task='t-other'), kit)
        assert held.get('code') == 'unit_held' and '다른 손님' not in held['error'], held
        assert held['alternatives'] == [] and held['held_until'] >= r['payload']['iat'] + 300, held
        u2 = dict(unit, unit='u-t2', cert={'unit': 'u-t2', 'grade': 'B'})
        # A substitute with unassigned payment evidence is not an eligible checkout unit.
        with open(log, 'r+', encoding='utf-8') as fp:
            saved = fp.read()
            prev = dict(rows[0], event='issued', holder='t-other2', order='o-historical', unit='u-t2',
                        ts=r['payload']['iat'] - 350, digest_hex='a1' * 32, buyer='Fixture-0001')
            fp.write(json.dumps(prev) + '\n' + json.dumps(dict(prev, holder='another', digest_hex='a2' * 32)) + '\n')
        try:
            historical = {'kind': 'paid_unsettled', 'checkout_order': 'o-historical'}
            blocked = run(dict(a, order='o-t3', inquiry_task='t-other2', _payments=[historical],
                               _inventory=dict(inv, units=[unit, u2])), kit)
            assert not blocked['ok'] and 'checkout_jwt' not in blocked, blocked.get('ok')
            assert not blocked.get('alternatives'), blocked.get('alternatives')
            other = run(dict(a, order='o-t3-other', buyer='Fixture-0001', inquiry_task='t-unrelated',
                             _payments=[historical], _inventory=dict(inv, units=[unit, u2])), kit)
            assert other['ok'] and other['payload']['unit'] == 'u-t2', other
        finally:
            with open(log, 'w', encoding='utf-8') as fp:
                fp.write(saved)
        r2 = run(dict(a, order='o-t3', inquiry_task='t-other2', _inventory=dict(inv, units=[unit, u2])), kit)
        assert r2['ok'] and r2['payload']['unit'] == 'u-t2', r2                # held unit gives way to the same SKU/grade
        assert r2['substituted_hold'] == {'unit': unit['unit'], 'until': held['held_until']}, r2
        assert 'substituted_hold' not in r2['payload'] and r2['payload']['price'] == r['payload']['price'], r2
        u3 = dict(u2, unit='u-t3', grade='C', cert={'unit': 'u-t3', 'grade': 'C'}, cost=30000)
        u4 = dict(u2, unit='u-t4', cost=80000, cert={'unit': 'u-t4', 'grade': 'B'})       # same grade, floor above price
        u5 = dict(u2, unit='u-t5', sku='G9', cert={'unit': 'u-t5', 'grade': 'B'})         # other SKU: never offered
        x = run(dict(a, order='o-t4', inquiry_task='t-x', _inventory=dict(inv, units=[unit, u2, u3, u4, u5])), kit)
        assert x.get('code') == 'unit_held' and '다른 손님' not in x['error'], x  # u-t2 is held by o-t3 now
        alts = x['alternatives']
        assert [y['unit'] for y in alts] == ['u-t3', 'u-t4'], alts              # cheapest floor first, same SKU only
        assert alts[0] == {'unit': 'u-t3', 'grade': 'C', 'floor': 33753, 'hours_left': None}, alts
        assert alts[1]['grade'] == 'B' and alts[1]['floor'] == 89309, alts
        assert x['cheapest'] == alts[0], x
        # 11/27 21:40 (1cf95a03, 8c3ecf3f): the 6 cheapest were all C or 떨이 while a 66 h B was free, so held_result had no
        # longest. A good unit (not C, not 떨이, 12 h or more or undated) past the 6th takes the 6th place; else as before.
        fa, tn = run.__globals__['free_alternatives'], time.time()
        held_u = dict(unit, unit='u-h0', sku='G7', grade='A', cert={'unit': 'u-h0', 'grade': 'A'})
        cs = [dict(unit, unit=f'u-c{i}', sku='G7', grade='C', cost=1000 + 100 * i, cert={'unit': f'u-c{i}', 'grade': 'C'})
              for i in range(7)]
        b66 = dict(unit, unit='u-b66', sku='G7', cost=9000, expires_at=tn + 66 * 3600, cert={'unit': 'u-b66', 'grade': 'B'})
        b30 = dict(b66, unit='u-b30', expires_at=tn + 30 * 3600, cert={'unit': 'u-b30', 'grade': 'B'})
        b5 = dict(b66, unit='u-b5', cost=500, expires_at=tn + 5 * 3600, cert={'unit': 'u-b5', 'grade': 'B'})   # under 12 h
        c9 = dict(cs[0], unit='u-c9', cost=99000, cert={'unit': 'u-c9', 'grade': 'C'})
        def fx(units):
            return [y['unit'] for y in fa(kit, {'units': [held_u] + units}, held_u, 'o-fa', tn, 'h-fa', False, [])]
        assert fx(cs + [b30, b66]) == ['u-c0', 'u-c1', 'u-c2', 'u-c3', 'u-c4', 'u-b66'], fx(cs + [b30, b66])
        assert fx(cs[:3] + [b66]) == ['u-c0', 'u-c1', 'u-c2', 'u-b66']          # 6 or fewer: as before
        assert fx(cs[:5] + [b30, b66]) == ['u-c0', 'u-c1', 'u-c2', 'u-c3', 'u-c4', 'u-b30']   # a good one in the 6: as before
        assert fx(cs + [b5]) == ['u-b5', 'u-c0', 'u-c1', 'u-c2', 'u-c3', 'u-c4']   # no good unit at all: as before
        assert fx(cs + [c9]) == ['u-c0', 'u-c1', 'u-c2', 'u-c3', 'u-c4', 'u-c5']
        assert fx(cs[:5] + [b5, b66]) == ['u-b5', 'u-c0', 'u-c1', 'u-c2', 'u-c3', 'u-b66']   # the 6th place, not appended
        und = dict(b66, unit='u-bn', expires_at=None, cert={'unit': 'u-bn', 'grade': 'B'})
        assert fx(cs + [b66, und])[-1] == 'u-bn'                                # undated reads as the longest (held_result)
        big = fa(kit, {'units': [held_u] + cs + [b66]}, held_u, 'o-fa', tn, 'h-fa', False, [])
        assert big[-1]['grade'] == 'B' and 'clearance' not in big[-1] and big[-1]['hours_left'] >= 65.9, big
        clock = run.__globals__['time']                                        # freeze the tool's clock below
        run.__globals__['time'] = type('T', (), {'time': staticmethod(lambda: 1795650000.0),
                                                     'monotonic': staticmethod(time.monotonic)})
        try:
            T = 1795650000
            ud = dict(unit, unit='u-d', cert={'unit': 'u-d', 'grade': 'B'})
            d0 = dict(a, unit='u-d', order='o-d1', inquiry_task='h-d', _inventory=dict(inv, units=[ud]))
            first = run(d0, kit)
            again = run(dict(d0, order='o-d2'), kit)                            # same terms, same second: same JWT
            assert again['ok'] and again['order'] == 'o-d1' and again.get('reused'), again
            assert again['checkout_jwt'] == first['checkout_jwt'], again
            with open(FILES[0]) as f:
                assert f.read().count(logic_digest(first['checkout_jwt'])) == 1   # one JWT, one order
            with open(FILES[0], 'a') as f:
                f.write('{"event":"issued","ts":%d,"order":"o-old","unit":"u-old","digest_hex":"x1"}\n' % (T - 10))
                for i, back in enumerate((1000, 760, 520, 280, 40)):            # h-c reissued u-c back to back
                    f.write('{"event":"issued","ts":%d,"order":"o-c%d","unit":"u-c","digest_hex":"c%d","holder":"h-c"}\n'
                            % (T - back, i, i))
                f.write('{"event":"issued","ts":%d,"order":"o-e","unit":"u-e","digest_hex":"e1","holder":"h-e"}\n' % (T - 40))
            uo, uc, ue = (dict(unit, unit=n, cert={'unit': n, 'grade': 'B'}) for n in ('u-old', 'u-c', 'u-e'))
            many = dict(inv, units=[uo, uc, ue])
            old = run(dict(a, unit='u-old', order='o-n1', inquiry_task='h-new', _inventory=many), kit)
            assert old.get('code') == 'unit_held', old                          # a row without holder still holds
            w = run(dict(a, unit='u-c', order='o-n2', inquiry_task='h-c', _inventory=many), kit)
            assert w.get('code') == 'reissue_wait' and w['held_until'] == T - 40 + 300, w
            e = run(dict(a, unit='u-e', order='o-n3', inquiry_task='h-e', _inventory=many), kit)
            assert e['ok'] and e['payload']['unit'] == 'u-e', e                 # a short own chain is spared
        finally:
            run.__globals__['time'] = clock
        assert 'grade_evidence' not in r, r                                      # a certificate with its grade needs no note
        gcert = {'cert': {'unit': 'u-0a0b0c0d0e0f', 'sku': 'G1', 'kind': 'food', 'supplied_at': 1795600000, 'expires_at': 4102444800,
                          'grade': None}, 'sig': 's'}                           # the market's food certificate: grade null
        ug = dict(unit, unit='u-0a0b0c0d0e0f', expires_at=4102444800, cert=gcert)
        g1 = run(dict(a, unit='u-0a0b0c0d0e0f', order='o-g1', inquiry_task='h-g', _inventory=dict(inv, units=[ug])), kit)
        assert g1['ok'] and g1['grade_evidence'] == {'unit': 'u-0a0b0c0d0e0f', 'claim': 'B', 'supplied_at': 1795600000,
                                                     'expires_at': 4102444800}, g1
        assert 'grade_evidence' not in g1['payload'] and g1['payload']['cert'] == gcert, g1   # signed checkout unchanged
        ux = dict(ug, unit='u-0a0b0c0d0e1f', cert=dict(gcert, cert=dict(gcert['cert'], unit='u-other')))
        gx = run(dict(a, unit='u-0a0b0c0d0e1f', order='o-x1', inquiry_task='h-x', _inventory=dict(inv, units=[ux])), kit)
        assert gx['ok'] and 'grade_evidence' not in gx, gx                      # a certificate of another unit proves nothing
        for n, bad in enumerate(({'expires_at': 10 ** 400}, {'expires_at': 1.7e12}, {'kind': 'goods'}, {'grade': 'B'})):
            ub = dict(ug, unit='u-0a0b0c0d0e2%d' % n, cert=dict(gcert, cert=dict(gcert['cert'], unit='u-0a0b0c0d0e2%d' % n, **bad)))
            gb = run(dict(a, unit=ub['unit'], order='o-b%d' % n, inquiry_task='h-b%d' % n, _inventory=dict(inv, units=[ub])), kit)
            assert gb['ok'] and 'grade_evidence' not in gb, (bad, gb)            # odd certificates: no note, checkout still goes
        assert r.get('quote') == 78675 and 'quote_note' not in r, r                # first price became the shown price
        uq = [dict(unit, unit='u-q%d' % i, cert={'unit': 'u-q%d' % i, 'grade': 'B'}) for i in (1, 2)]
        uc = dict(unit, unit='u-q3', grade='C', cost=30000, cert={'unit': 'u-q3', 'grade': 'C'})
        ug = dict(unit, unit='u-q4', sku='G2', cert={'unit': 'u-q4', 'grade': 'B'})
        qi = dict(inv, units=uq + [uc, ug])
        q = dict(a, _inventory=qi, inquiry_task='t-q', task='t-q')
        q.pop('price')
        nq = run(dict(q, unit='u-q4', order='o-q4'), kit)
        assert nq.get('code') == 'no_quote' and not nq['ok'], nq                # no shown price yet, no guess
        p1 = run(dict(q, unit='u-q1', order='o-q1'), kit)
        assert p1['ok'] and p1['payload']['price'] == 78675 and p1['quote'] == 78675, p1   # price left out: shown price
        p2 = run(dict(q, unit='u-q2', order='o-q2', inquiry_task='t-q2', task='t-q2', price=80000), kit)
        assert p2['ok'] and p2['payload']['price'] == 80000, p2                  # a differing price is not refused
        assert p2['quote'] == 78675 and '78,675' in p2['quote_note'], p2
        p3 = run(dict(q, unit='u-q3', claim='C', order='o-q3', inquiry_task='t-q3', task='t-q3', price=90000), kit)
        # owner-0910 (12/1 01:54 단팥빵 G78043c87): B checkout at 8,175 stored as B 7,573 because a stale A 7,464 sat
        # above it (quote_fit cuts to a higher grade's quote). A first price over a higher grade's stored quote is not
        # stored (C still never shown above B); the checkout keeps the agreed price and the answer says it was not stored.
        assert p3['ok'] and p3['payload']['price'] == 90000 and 'quote' not in p3, p3
        assert '저장하지 않았' in p3['quote_note'], p3
        with open(FILES[3], encoding='utf-8') as f:
            assert 'G1|C' not in json.load(f)
        with open(FILES[3], encoding='utf-8') as f:
            qq = json.load(f)
        qq['G5|A'] = {'price': 7464, 'ts': qq['G1|B']['ts'], 'by': 'restock_shoutout'}
        with open(FILES[3], 'w', encoding='utf-8') as f:
            json.dump(qq, f)
        ub5 = dict(unit, unit='u-q5', sku='G5', cost=4455, cert={'unit': 'u-q5', 'grade': 'B'})
        ub6 = dict(unit, unit='u-q6', sku='G5', cost=4455, cert={'unit': 'u-q6', 'grade': 'B'})
        b5 = run(dict(q, unit='u-q5', order='o-q5', inquiry_task='t-q5', task='t-q5', price=8175,
                      _inventory=dict(qi, units=[ub5, ub6])), kit)
        assert b5['ok'] and b5['payload']['price'] == 8175 and 'quote' not in b5 and '저장하지 않았' in b5['quote_note'], b5
        with open(FILES[3], encoding='utf-8') as f:
            assert 'G5|B' not in json.load(f)                                  # not cut to 7,573 / 7,464
        b6 = run(dict(q, unit='u-q6', order='o-q6', inquiry_task='t-q6', task='t-q6', price=7000,
                      _inventory=dict(qi, units=[ub5, ub6])), kit)
        assert b6['ok'] and b6['quote'] == 7000 and 'quote_note' not in b6, b6   # under the cap: stored as before
        # owner-0910 D1 (김치 Gee21123c B 12/1 06:26: one unit at cost 7,816 lifted the B shown price from 8,452 to its
        # 9,105 and none of 5 B units sold for 3 h): the grade's shown price clears its cheapest unit; a checkout under
        # the asked unit's own floor moves to a same SKU and grade unit it clears, else a price left out rises to it
        kd = dict(unit, unit='u-kd', sku='GK', cost=7816, expires_at=None, cert={'unit': 'u-kd', 'grade': 'B'})
        kc = dict(kd, unit='u-kc', cost=5659, cert={'unit': 'u-kc', 'grade': 'B'})
        qq = json.load(open(FILES[3], encoding='utf-8'))
        qq['GK|B'] = {'price': 8452, 'ts': qq['G1|B']['ts'], 'by': 'forum_menu'}
        json.dump(qq, open(FILES[3], 'w', encoding='utf-8'))
        kq = dict(q, unit='u-kd', _inventory=dict(qi, units=[kd, kc]))
        mv = run(dict(kq, order='o-kd1', inquiry_task='t-kd1', task='t-kd1'), kit)
        assert mv['ok'] and mv['payload']['unit'] == 'u-kc' and mv['payload']['price'] == 8452, mv   # was u-kd at 9,105
        assert mv['quote'] == 8452 and mv['unit_floor']['unit'] == 'u-kd' and 'quote_note' not in mv, mv
        # review floor-r1 M1: a stand-in with under 12 h left goes after one with more (both fit; soonest otherwise)
        ks = dict(kc, unit='u-ks', sku='GKS', expires_at=time.time() + 5 * 3600, cert={'unit': 'u-ks', 'grade': 'B'})
        kg = dict(kc, unit='u-kg', sku='GKS', expires_at=time.time() + 300 * 3600, cert={'unit': 'u-kg', 'grade': 'B'})
        kn = dict(kc, unit='u-kn', sku='GKS', expires_at=None, cert={'unit': 'u-kn', 'grade': 'B'})
        kx = dict(kd, unit='u-kx', sku='GKS', cert={'unit': 'u-kx', 'grade': 'B'})
        qq = json.load(open(FILES[3], encoding='utf-8'))
        qq['GKS|B'] = {'price': 8452, 'ts': qq['G1|B']['ts'], 'by': 'forum_menu'}
        json.dump(qq, open(FILES[3], 'w', encoding='utf-8'))
        sh = run(dict(kq, unit='u-kx', order='o-ks1', inquiry_task='t-ks1', task='t-ks1', _inventory=dict(qi, units=[ks, kn, kg, kx])), kit)
        assert sh['ok'] and sh['payload']['unit'] == 'u-kg', sh
        mx = run(dict(kq, order='o-kd2', inquiry_task='t-kd1', task='t-kd1', price=8500), kit)   # u-kc: t-kd1 holds it
        assert mx['ok'] and mx['payload']['unit'] == 'u-kc' and mx['payload']['price'] == 8500, mx   # a given price too
        ka = dict(kc, cert={'unit': 'u-kc', 'grade': 'A'})                     # the cheap one cannot stand in
        ri = run(dict(kq, order='o-kd3', inquiry_task='t-kd3', task='t-kd3', _inventory=dict(qi, units=[kd, ka])), kit)
        assert ri['ok'] and ri['payload']['unit'] == 'u-kd' and ri['payload']['price'] == 9105, ri   # its own floor
        assert ri['unit_floor']['raised_from'] == 8452, ri
        lo = run(dict(kq, order='o-kd4', inquiry_task='t-kd4', task='t-kd4', price=8452, _inventory=dict(qi, units=[kd, ka])), kit)
        assert not lo['ok'] and lo['floor'] == 9105, lo                        # never under a unit's own floor
        # owner-0910 D2 (12/1 08:31 41bd7404): a reissue for the same inquiry without price keeps its last price
        ur = dict(kc, unit='u-kr', sku='GR', cert={'unit': 'u-kr', 'grade': 'B'})
        ur2 = dict(ur, unit='u-kr2', cert={'unit': 'u-kr2', 'grade': 'B'})
        qq = json.load(open(FILES[3], encoding='utf-8'))
        qq['GR|B'] = {'price': 8452, 'ts': qq['G1|B']['ts'], 'by': 'forum_menu'}
        json.dump(qq, open(FILES[3], 'w', encoding='utf-8'))
        rq = dict(kq, unit='u-kr', _inventory=dict(qi, units=[ur, ur2]))
        r1 = run(dict(rq, order='o-kr1', inquiry_task='t-kr', task='t-kr', price=9000), kit)
        assert r1['ok'] and r1['payload']['price'] == 9000, r1
        r2 = run(dict(rq, order='o-kr2', inquiry_task='t-kr', task='t-kr'), kit)
        assert r2['ok'] and r2['payload']['price'] == 9000 and r2['reissue']['order'] == 'o-kr1', r2   # not 8,452
        r3 = run(dict(rq, unit='u-kr2', order='o-kr3', inquiry_task='t-kr3', task='t-kr3'), kit)
        assert r3['ok'] and r3['payload']['price'] == 8452 and 'reissue' not in r3, r3   # another inquiry: shown price
        # review r1 I1: the inquiry's last price under this unit's floor is not kept and does not stop the raise
        kh = dict(kd, unit='u-kh', sku='GH', cert={'unit': 'u-kh', 'grade': 'B'})
        kl = dict(kc, unit='u-kl', sku='GH', cert={'unit': 'u-kl', 'grade': 'B'})
        qq = json.load(open(FILES[3], encoding='utf-8'))
        qq['GH|B'] = {'price': 8452, 'ts': qq['G1|B']['ts'], 'by': 'forum_menu'}
        json.dump(qq, open(FILES[3], 'w', encoding='utf-8'))
        km = dict(kc, unit='u-km', sku='GH', cert={'unit': 'u-km', 'grade': 'B'})
        hq = dict(kq, _inventory=dict(qi, units=[km, kl, kh]))
        assert run(dict(hq, unit='u-km', order='o-kh1', inquiry_task='t-kh', task='t-kh'), kit)['payload']['price'] == 8452
        hl = dict(hq, _inventory=dict(qi, units=[kl, kh]))                   # u-km sold; u-kl held by another inquiry
        assert run(dict(hl, unit='u-kl', order='o-kh0', inquiry_task='t-kh0', task='t-kh0'), kit)['ok']
        h2 = run(dict(hl, unit='u-kh', order='o-kh2', inquiry_task='t-kh', task='t-kh'), kit)
        assert h2['ok'] and h2['payload']['price'] == 9105 and 'reissue' not in h2, h2   # was refused
        assert h2['unit_floor']['raised_from'] == 8452, h2
        lp = run.__globals__['_last_price']
        rows = [{'event': 'issued', 'ts': 100, 'holder': 'h', 'sku': 'S', 'grade': 'B', 'price': 7000, 'order': 'o1', 'digest_hex': 'd1'}]
        assert lp(rows, 'h', 'S', 'B', 160) == {'price': 7000, 'order': 'o1'}
        assert lp(rows + [{'event': 'settled', 'digest_hex': 'd1', 'settlement_bound': True}], 'h', 'S', 'B', 160) is None   # paid: a new sale
        assert lp(rows + [{'event': 'delivery_waived', 'digest_hex': 'd1'}], 'h', 'S', 'B', 160) is None   # never seen (M3)
        assert lp(rows + [{'event': 'refused', 'digest_hex': 'd1'}], 'h', 'S', 'B', 160)['price'] == 7000   # refused: kept
        assert lp(rows, 'h', 'S', 'B', 100 + 900) is None and lp(rows, 'h', 'S', 'C', 160) is None
        clock = run.__globals__['time']                                        # clearance (떨이 11/26 19:05)
        run.__globals__['time'] = type('T', (), {'time': staticmethod(lambda: 1795650000.0),
                                                     'monotonic': staticmethod(time.monotonic)})
        try:
            T = 1795650000
            uk = {'unit': 'u-k1', 'sku': 'G7', 'name': '계란 20구', 'kind': 'food', 'category': '식품>계란/유제품>계란',
                  'list_price': 12900, 'cost': 5000, 'grade': 'C', 'supplied_at': T - 3600, 'expires_at': T + 6 * 3600,
                  'cert': {'unit': 'u-k1', 'grade': None}}
            uw = dict(uk, unit='u-k2', sku='G00b8acf0', name='몽베스트 생수 2Lx6병', cert={'unit': 'u-k2', 'grade': None})
            uf = dict(uk, unit='u-k3', sku='G8', expires_at=T + 40 * 3600, cert={'unit': 'u-k3', 'grade': None})
            ki = dict(inv, units=[uk, uw, uf])
            k = dict(a, _inventory=ki, claim='C', inquiry_task='t-k', task='t-k')
            k.pop('price')
            c1 = run(dict(k, unit='u-k1', order='o-k1'), kit)                  # r = 6 / min(96, 48) = 0.125
            assert c1['ok'] and c1['payload']['price'] == 4840, c1              # 0.6 x 12,900 x (0.5 + 0.125)
            assert c1['clearance'] == dict(c1['clearance'], price=4840, floor=2945, hours_left=6.0, loss=True), c1
            assert '떨이' in c1['clearance']['note'] and 'quote_note' not in c1, c1
            # owner-0910 D2 (41bd7404 사과 2kg C: 5,394 refused, the reissue without price went out at 4,180)
            uz = dict(uk, unit='u-kz', sku='G7Z', cert={'unit': 'u-kz', 'grade': None})
            kz = dict(k, unit='u-kz', _inventory=dict(ki, units=[uz]))
            k1 = run(dict(kz, order='o-kc1', inquiry_task='t-kc', task='t-kc', price=6000), kit)
            assert k1['ok'] and k1['payload']['price'] == 6000, k1
            k2 = run(dict(kz, order='o-kc2', inquiry_task='t-kc', task='t-kc'), kit)
            assert k2['ok'] and k2['payload']['price'] == 6000 and 'clearance' not in k2, k2   # was 4,840
            assert k2['reissue']['order'] == 'o-kc1', k2
            # review r1 I2: a kept clearance price is never stored as the shown price (GC has no quote)
            gc1 = dict(uk, unit='u-gc1', sku='GC', cert={'unit': 'u-gc1', 'grade': None})
            gc2 = dict(gc1, unit='u-gc2', cost=1000, expires_at=None, cert={'unit': 'u-gc2', 'grade': None})
            gq = dict(k, _inventory=dict(ki, units=[gc1, gc2]))
            g1 = run(dict(gq, unit='u-gc1', order='o-gc1', inquiry_task='t-gc', task='t-gc'), kit)
            assert g1['ok'] and 'clearance' in g1, g1
            g2 = run(dict(gq, unit='u-gc2', order='o-gc2', inquiry_task='t-gc', task='t-gc'), kit)
            assert g2['ok'] and g2['payload']['price'] == g1['payload']['price'] and 'reissue' in g2, g2
            with open(FILES[3]) as f:
                assert 'GC|C' not in f.read()                                    # not the C shown price for 24 h
            # review r1 C1: the held branch never signs a stand-in under its own floor (X on clearance held by
            # another inquiry, Y the only other unit, dear and not on clearance; the shown price clears only Z's floor)
            xx = dict(uk, unit='u-sx', sku='GS', cost=7816, list_price=20000, supplied_at=T - 100 * 3600,
                      expires_at=T + 20 * 3600, cert={'unit': 'u-sx', 'grade': None})   # r = 20/48: break-even floor 8,315
            yy = dict(xx, unit='u-sy', cost=7000, expires_at=None, cert={'unit': 'u-sy', 'grade': None})
            zz = dict(yy, unit='u-sz', cost=5000, cert={'unit': 'u-sz', 'grade': None})
            qd = json.load(open(FILES[3]))
            qd['GS|C'] = {'price': 6000, 'ts': T - 60, 'by': 'forum_menu'}
            json.dump(qd, open(FILES[3], 'w'))
            sq = dict(k, _inventory=dict(ki, units=[xx, yy, zz]))
            assert run(dict(sq, unit='u-sx', order='o-sx1', inquiry_task='t-sx1', task='t-sx1'), kit)['ok']
            assert run(dict(sq, unit='u-sz', order='o-sz1', inquiry_task='t-sz1', task='t-sz1'), kit)['ok']   # Z held too
            sy = run(dict(sq, unit='u-sx', order='o-sx2', inquiry_task='t-sx2', task='t-sx2'), kit)
            fy = 8197                                                             # ceil((7000 + 205 + 210 + 700) / 0.99)
            assert sy['ok'] and sy['payload']['unit'] == 'u-sy' and sy['payload']['price'] == fy, sy   # was 6,000
            # review floor-r2 I1: with Z free (listed after Y), Z clears the shown price and is the stand-in at 6,000
            xx2, yy2, zz2 = (dict(v, unit=v['unit'] + '2', sku='GS2', cert={'unit': v['unit'] + '2', 'grade': None})
                             for v in (xx, yy, zz))
            qd = json.load(open(FILES[3]))
            qd['GS2|C'] = {'price': 6000, 'ts': T - 60, 'by': 'forum_menu'}
            json.dump(qd, open(FILES[3], 'w'))
            s2 = dict(k, _inventory=dict(ki, units=[xx2, yy2, zz2]))
            assert run(dict(s2, unit='u-sx2', order='o-s2a', inquiry_task='t-s2a', task='t-s2a'), kit)['ok']
            sz = run(dict(s2, unit='u-sx2', order='o-s2b', inquiry_task='t-s2b', task='t-s2b'), kit)
            assert sz['ok'] and sz['payload']['unit'] == 'u-sz2' and sz['payload']['price'] == 6000, sz
            with open(FILES[3]) as f:
                assert 'G7|C' not in f.read()                                    # a clearance price is not the shown price
            lo = run(dict(k, unit='u-k1', order='o-k2', inquiry_task='t-k2', task='t-k2', price=2900), kit)
            assert not lo['ok'] and lo['floor'] == 2945, lo                     # under cost, not under the clearance floor
            ok = run(dict(k, unit='u-k1', order='o-k3', inquiry_task='t-k', task='t-k', price=2945), kit)
            assert ok['ok'] and ok['payload']['price'] == 2945, ok
            u6 = dict(uk, unit='u-k6', cost=100, expires_at=T + 40 * 3600, cert={'unit': 'u-k6', 'grade': None})
            sw = run(dict(k, unit='u-k1', order='o-k6', inquiry_task='t-k6', task='t-k6', _inventory=dict(ki, units=[uk, u6])), kit)
            assert sw['ok'] and sw['payload']['unit'] == 'u-k6' and 'clearance' not in sw, sw   # held: swapped to a unit
            with open(FILES[3]) as f:                                            # not on clearance; its auto price
                assert 'G7|C' not in f.read()                                    # is never stored as the quote (I1)
            u7 = dict(uk, unit='u-k7', sku='G9', expires_at=T + 19 * 3600, cert={'unit': 'u-k7', 'grade': None})
            u8 = dict(u7, unit='u-k8', expires_at=T + 40 * 3600, cert={'unit': 'u-k8', 'grade': None})
            i78 = dict(ki, units=[u7, u8])
            assert run(dict(k, unit='u-k7', order='o-k7', inquiry_task='t-k7', task='t-k7', _inventory=i78), kit)['ok']
            hp = run(dict(k, unit='u-k7', order='o-k8', inquiry_task='t-k8', task='t-k8', price=6930, _inventory=i78), kit)
            assert hp['ok'] and hp['payload']['unit'] == 'u-k8' and hp['payload']['price'] == 6930, hp
            with open(FILES[3]) as f:
                assert 'G9|C' not in f.read()                                    # a held clearance unit's price, given
                                                                                  # explicitly, is not stored either
            wn = run(dict(k, unit='u-k2', order='o-k4', inquiry_task='t-k4', task='t-k4'), kit)
            assert wn.get('code') == 'no_quote', wn                              # water: never on clearance
            fr = run(dict(k, unit='u-k3', order='o-k5', inquiry_task='t-k5', task='t-k5', price=3000), kit)
            assert not fr['ok'] and fr['floor'] == 5975, fr                      # 40 h of 48 left: the usual floor
            # cash-out (11/27): a quote stored by 'cashout' carries its own floor under cost; nothing else does
            um = dict(uk, unit='u-m1', sku='GM', name='우유 24팩', category='식품>계란/유제품>우유/두유', cost=12235,
                      grade='C', expires_at=T + 29 * 3600, cert={'unit': 'u-m1', 'grade': None})
            im = dict(ki, units=[um])
            qd = json.load(open(FILES[3])) if os.path.exists(FILES[3]) else {}
            qd['GM|C'] = {'price': 11790, 'ts': T - 60, 'by': 'cashout', 'floor': 11790}
            json.dump(qd, open(FILES[3], 'w'))
            m = dict(k, _inventory=im, unit='u-m1', claim='C')
            m1 = run(dict(m, order='o-m1', inquiry_task='t-m1', task='t-m1'), kit)
            assert m1['ok'] and m1['payload']['price'] == 11790, m1             # under the goal (3) floor 14,015
            assert m1['cashout']['floor'] == 11790 and 'clearance' not in m1 and 'quote_note' not in m1, m1
            m2 = run(dict(m, order='o-m2', inquiry_task='t-m2', task='t-m2', price=11000), kit)
            assert not m2['ok'] and m2['floor'] == 11790, m2                    # not under the cash-out floor
            ul = dict(um, unit='u-m5', expires_at=T + 200 * 3600, cert={'unit': 'u-m5', 'grade': None})
            ml = dict(m, _inventory=dict(ki, units=[um, ul]), unit='u-m5')     # review I1: a 200 h unit of the same grade
            m5 = run(dict(ml, order='o-m5', inquiry_task='t-m5', task='t-m5'), kit)
            assert not m5['ok'] and m5['code'] == 'cashout_unit' and m5['floor'] == 14015, m5
            assert [x['unit'] for x in m5['cashout_units']] == ['u-m1'] and m5['cashout_units'][0]['floor'] == 11790, m5
            m6 = run(dict(ml, order='o-m6', inquiry_task='t-m6', task='t-m6', price=14015), kit)
            assert m6['ok'] and m6['payload']['unit'] == 'u-m5' and 'cashout' not in m6, m6   # at its own floor: issued
            u7 = dict(um, unit='u-m7', expires_at=T + 20 * 3600, cert={'unit': 'u-m7', 'grade': None})
            m7 = run(dict(m, _inventory=dict(ki, units=[u7]), unit='u-m7', order='o-m7', inquiry_task='t-m7', task='t-m7'), kit)
            assert m7['ok'] and m7['payload']['price'] <= 11790, m7            # r2 I-N1: clearance never over cash-out
            assert 'clearance' not in m7 or m7['clearance']['price'] <= 11790, m7
            qd['GM|C'] = {'price': 11790, 'ts': T - 60, 'by': 'forum_menu', 'floor': 11790}
            json.dump(qd, open(FILES[3], 'w'))
            m = dict(m, _inventory=dict(ki, units=[dict(um, unit='u-m3', cert={'unit': 'u-m3', 'grade': None})]), unit='u-m3')
            m3 = run(dict(m, order='o-m3', inquiry_task='t-m3', task='t-m3'), kit)
            assert m3['ok'] and m3['payload']['price'] == 14015 and 'cashout' not in m3, m3   # floor only from cashout
            qd['GM|C'] = {'price': 11790, 'ts': T - 25 * 3600, 'by': 'cashout', 'floor': 11790}
            json.dump(qd, open(FILES[3], 'w'))
            m = dict(m, _inventory=dict(ki, units=[dict(um, unit='u-m4', cert={'unit': 'u-m4', 'grade': None})]), unit='u-m4')
            m4 = run(dict(m, order='o-m4', inquiry_task='t-m4', task='t-m4', price=11790), kit)
            assert not m4['ok'] and m4['floor'] == 14015, m4                    # a day old: the usual floor again
            # markdown (재고 정리 11/30 18:5x): Gf94dc1cb, 22 days left, cost 30,802 -> shown 11,500, floor 9,500
            ud = dict(um, unit='u-dj1', sku='Gf94dc1cb', name='안동제비원 전통된장 3kg', category='식품>장류>된장',
                      cost=30802, grade='B', expires_at=T + 22 * 86400, cert={'unit': 'u-dj1', 'grade': None})
            qd['Gf94dc1cb|B'] = {'price': 47175, 'ts': T - 60, 'by': 'check_item_inventory'}
            json.dump(qd, open(FILES[3], 'w'))
            def dk(n, **kv):                                                     # one fresh unit a case (no hold)
                u = dict(ud, unit=f'u-dj{n}', cert={'unit': f'u-dj{n}', 'grade': None})
                return run(dict(k, _inventory=dict(ki, units=[u]), unit=f'u-dj{n}', claim='B', order=f'o-dj{n}',
                                inquiry_task=f't-dj{n}', task=f't-dj{n}', **kv), kit)
            d1 = dk(1)
            assert d1['ok'] and d1['payload']['price'] == 11500 and 'clearance' not in d1, d1   # not 47,175
            d2 = dk(2, price=9500)
            assert d2['ok'] and d2['payload']['price'] == 9500 and d2['cashout']['floor'] == 9500, d2
            d3 = dk(3, price=9490)
            assert not d3['ok'] and d3['floor'] == 9500, d3                     # never under the markdown floor
            d4 = dk(4, price=47175)
            assert d4['ok'] and d4['payload']['price'] == 47175, d4             # an agreed higher price still issues
            uo = dict(ud, unit='u-dj5', sku='GX', cert={'unit': 'u-dj5', 'grade': None})
            qd['GX|B'] = {'price': 47175, 'ts': T - 60, 'by': 'check_item_inventory'}
            json.dump(qd, open(FILES[3], 'w'))
            mo = dict(k, _inventory=dict(ki, units=[uo]), unit='u-dj5', claim='B')
            d5 = run(dict(mo, order='o-dj5', inquiry_task='t-dj5', task='t-dj5', price=11500), kit)
            assert not d5['ok'] and d5['floor'] == 34645, d5                    # another SKU: the cost floor as before
        finally:
            run.__globals__['time'] = clock
        mand = {'mandate': {'tx_hash': '0x' + 'a' * 64}}
        s = {'op': 'settle', 'order': 'o-t1', 'checkout_jwt': r['checkout_jwt'], 'checkout_mandate': {}, 'payment_mandate': mand,
             '_inventory': {'wallet': shop, 'units': []}}
        assert '우리가 낸' in run(dict(s, checkout_jwt='x.y.z'), kit)['error']
        assert '다른 주문' in run(dict(s, order='o-other'), kit)['error']
        with open('logs/refunds.test.jsonl', 'w') as f:
            f.write('{"purpose":"refund","order":"o-x","paid_tx":"0x%s","tx_hash":"0x1"}\n' % ('a' * 64))
        rr = run(s, kit); assert '환불' in rr['error'], rr
        os.remove('logs/refunds.test.jsonl')
        # refund owed review r3 (W-20261124-2007): the refund line's paid_tx in other case is the same payment
        with open('logs/refunds.test.jsonl', 'w') as f:
            f.write('{"purpose":"refund","order":"o-x","paid_tx":"0x%s","nonce":4}\n' % ('A' * 64))
        rr = run(s, kit); assert '이미 환불' in rr.get('error', ''), rr
        os.remove('logs/refunds.test.jsonl')
        # a refund_send holds the refunds lock: settle waits, then asks again later, writing nothing
        import fcntl
        with open('logs/refunds.test.jsonl', 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            rl = run(dict(s, _lock_wait=0.3), kit)
        assert rl.get('retry') is True and '환불' in rl.get('error', ''), rl
        with open(FILES[0]) as f:
            assert '"unsettled"' not in f.read()
        # settle keeps a shared hold on the lock through its market calls, so refund_send cannot pay in between
        g0 = run.__globals__['sealed_settle']
        probe = []

        def sealed_probe(kit_, args_, order_):
            with open('logs/refunds.test.jsonl', 'a') as other:
                try:
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    probe.append('free')
                except BlockingIOError:
                    probe.append('held')
            return g0(kit_, args_, order_)
        run.__globals__['sealed_settle'] = sealed_probe
        try:
            run(dict(s, _tx_down=True), kit)
        finally:
            run.__globals__['sealed_settle'] = g0
        assert probe == ['held'], probe
        os.remove('logs/refunds.test.jsonl')
        d = run(dict(s, _tx_down=True), kit)
        assert d.get('retry') is True, d                                        # chain down: no record, ask again
        with open(FILES[0]) as f:
            assert '"unsettled"' not in f.read()
        g = run(s, kit)
        assert g.get('refund') is True, g                                       # paid, unit gone: refund path
        with open(FILES[0]) as f:
            assert '"unsettled"' in f.read()
        # refund owed review r6 I1: the unit is held, the POST answer is lost: a settle_sent row before it, no outcome row
        lost = run(dict(s, _inventory={'wallet': shop, 'units': [{'unit': 'u-t1'}]}), kit)
        assert lost.get('status') == 0 and not lost.get('ok'), lost
        with open(FILES[0]) as f:
            last = json.loads([l for l in f if l.strip()][-1])
        assert last.get('event') == 'settle_sent' and last.get('order') == 'o-t1' and last.get('tx_hash') == '0x' + 'a' * 64, last
        # review r7 I1: a retry while that POST has no answer and the unit is gone writes no unit_gone row
        n0 = sum(1 for _ in open(FILES[0]))
        again = run(s, kit)
        assert again.get('retry') is True and '앞선 정산 요청' in again.get('error', ''), again
        assert sum(1 for _ in open(FILES[0])) == n0
        # the unit still held: the retry sends the POST again (a new settle_sent row, then the lost answer again)
        held = run(dict(s, _inventory={'wallet': shop, 'units': [{'unit': 'u-t1'}]}), kit)
        assert held.get('status') == 0, held
        with open(FILES[0]) as f:
            assert sum(1 for l in f if '"settle_sent"' in l) == 2
        # review r9 I1: after SENT_OPEN the lost answer no longer blocks: the unit_gone way (refund) as before
        g1 = run.__globals__['SENT_OPEN']
        run.__globals__['SENT_OPEN'] = -5
        try:
            late = run(s, kit)
        finally:
            run.__globals__['SENT_OPEN'] = g1
        assert late.get('refund') is True, late
        # A legacy sale is already counted, but the exact checkout binding must still be recorded once.
        with open(FILES[1], 'a') as f:
            f.write(json.dumps({'order': s['order'], 'amount': 18000}) + '\n')
        sale_before = open(FILES[1]).read()
        recovered_tx = mand['mandate']['tx_hash']
        recovery = dict(s, _sealed_settles={s['order']: {'order': s['order'], 'tx_hash': recovered_tx, 'seq': 42}})
        assert not run(dict(recovery, _tx_bad=True), kit)['ok']
        assert run(recovery, kit)['settled'] and run(recovery, kit)['settled']
        bound = [json.loads(line) for line in open(FILES[0]) if '"settlement_bound":true' in line]
        assert [(b['order'], b['digest_hex'], b['tx_hash']) for b in bound] == [
            (s['order'], logic_digest(s['checkout_jwt']), recovered_tx)], bound
        assert open(FILES[1]).read() == sale_before
        # An initial response arrives after a recovery has already written the same settlement.
        # Use both real call paths, forcing the recovery to run in the mocked market POST.
        with open(FILES[1], 'w'):
            pass
        with open(FILES[0], 'r') as f:
            checkout_before = [line for line in f if '"settlement_bound":true' not in line]
        with open(FILES[0], 'w') as f:
            f.writelines(checkout_before)
        g = run.__globals__
        original_call = g['settle_call']
        receipt = {'order': s['order'], 'tx_hash': recovered_tx, 'amount': 18000}

        def delayed_reply(kit_, args_, body_):
            assert run(recovery, kit_)['settled']
            return 200, {'settled': True, 'mandate_receipt': receipt, 'ledger': 42}

        try:
            g['settle_call'] = delayed_reply
            first = run(dict(s, _inventory={'wallet': shop, 'units': [{'unit': 'u-t1'}]}), kit)
            assert first['settled'], first
        finally:
            g['settle_call'] = original_call
        with open(FILES[1]) as f:
            assert [json.loads(line)['order'] for line in f] == [s['order']], 'duplicate sale'
        with open(FILES[0]) as f:
            bound = [json.loads(line) for line in f if '"settlement_bound":true' in line]
        assert [(b['order'], b['digest_hex'], b['tx_hash']) for b in bound] == [
            (s['order'], logic_digest(s['checkout_jwt']), recovered_tx)], bound
        # W-20261201-1250 (12/1 12:19 김경열-9143 2,159): the customer paid checkout 62e52c37 (tx mined 12:19:13, market
        # order open), said "오류" at 12:19:21, and the agent issued -2 for the same unit at 12:19:34; both were paid.
        # 대표님 12:54: the model decides with payment_info; the shop refuses only a new checkout for a paid unit.
        up = dict(unit, unit='u-pp', sku='GPP', cert={'unit': 'u-pp', 'grade': 'B'})
        up2 = dict(up, unit='u-pp2', cert={'unit': 'u-pp2', 'grade': 'B'})
        pinv = dict(inv, units=[up, up2])
        pa = dict(a, unit='u-pp', order='t-pp', inquiry_task='t-pp', task='t-pp', price=78675, _inventory=pinv,
                  buyer='김경열-9143', _chain_paid=[], _ledger=[])
        p1 = run(pa, kit)
        assert p1['ok'] and p1['order'] == 't-pp', p1
        dg1 = logic_digest(p1['checkout_jwt'])
        assert 'payment_info' not in p1, p1                                       # a first checkout: no facts to give
        n_issued = sum(1 for l in open(FILES[0]) if '"issued"' in l)
        PAYTX = '0x' + '5' * 64
        # the one hard rule: money in with the earlier checkout's digest and the same unit -> no new checkout, the facts
        paid = run(dict(pa, order='t-pp-2', _chain_paid=[{'input': dg1, 'ok': True, 'tx': PAYTX}]), kit)
        assert not paid['ok'] and paid.get('code') == 'already_paid' and paid['order'] == 't-pp', paid
        assert paid['tx_hash'] == PAYTX and '다시 결제하지' in paid['error'], paid
        c0 = paid['payment_info']['checkouts'][-1]
        assert c0['paid'] is True and c0['digest_hex'] == dg1 and c0['tx_hash'] == PAYTX and c0['settle_pending'], c0
        assert c0['resendable'] is False and paid['payment_info']['chain_read'] == 'ok' and not c0['refund_owed'], paid
        # review-v2 I3: the payment seen is kept: past the chain window (chain read empty now) it still counts
        assert sum(1 for l in open(FILES[0]) if '"paid_seen"' in l) == 1
        kept_ = run(dict(pa, order='t-pp-2'), kit)
        assert kept_.get('code') == 'already_paid' and kept_['tx_hash'] == PAYTX, kept_
        assert sum(1 for l in open(FILES[0]) if '"paid_seen"' in l) == 1                    # written once
        # review-v2 I1: a sibling under its own floor whose stand-in would be the paid unit: never the paid unit
        cheap = dict(up, cost=1)
        sib_inv = dict(pinv, units=[cheap, dict(up2, cost=10 ** 6)])
        st_in = run(dict(pa, unit='u-pp2', order='t-pp-2', price=600, _inventory=sib_inv), kit)
        assert not st_in.get('ok') and st_in.get('payload', {}).get('unit') != 'u-pp', st_in
        assert sum(1 for l in open(FILES[0]) if '"issued"' in l) == n_issued, st_in
        keep_ = [l for l in open(FILES[0]).read().splitlines(True) if '"paid_seen"' not in l]
        open(FILES[0], 'w').writelines(keep_)
        ow = run(dict(pa, order='t-pp-2', _payments=[{'kind': 'paid_unsettled', 'checkout_order': 't-pp',
                                                      'tx_hash': '0x' + '8' * 64}]), kit)
        assert ow.get('code') == 'already_paid' and ow['tx_hash'] == '0x' + '8' * 64, ow     # the ledger's line
        with open(FILES[0], 'a') as f:
            f.write(json.dumps({'event': 'unsettled', 'digest_hex': dg1, 'order': 't-pp', 'ts': 1, 'post': True}) + '\n')
        uns = run(dict(pa, order='t-pp-2'), kit)
        assert uns.get('code') == 'already_paid' and uns['refund_owed'] is True, uns            # refused: refund owed
        assert uns['payment_info']['checkouts'][-1]['settle_pending'] is False, uns
        lines_ = open(FILES[0]).read().splitlines(True)
        open(FILES[0], 'w').writelines(lines_[:-1])
        # A settled transfer and a separate declined transfer can share a checkout.
        other_refund = '0x' + '9' * 64
        with open(FILES[0], 'a') as f:
            for ev, tx in [('settled', PAYTX), ('unsettled', other_refund)]:
                f.write(json.dumps(dict(event=ev, digest_hex=dg1, order='t-pp', ts=1, tx_hash=tx,
                                        settlement_bound=ev == 'settled', post=ev == 'unsettled')) + '\n')
        try:
            s = run(dict(pa, op='status'), kit)['payment_info']['checkouts'][-1]
            c = run(dict(pa, order='t-pp-2'), kit)
            for result in (s, c):
                assert result['tx_hash'] == PAYTX and result['refund_owed'], result
                assert result.get('refund_tx_hashes') == [other_refund], result
        finally:
            open(FILES[0], 'w').writelines(lines_[:-1])
        # facts only (no refusal): a failed tx, another checkout's payment, an open order, unreadable chain/market
        tnow = time.time()
        o_open = {'kind': 'order', 'ts': tnow - 5, 'data': {'order': 'o-kk', 'buyer': '김경열-9143', 'expires': tnow + 590}}
        for extra, check in (
                (dict(_chain_paid=[{'input': dg1, 'ok': False, 'tx': '0x' + '6' * 64}]), lambda i: not i['checkouts'][-1]['paid']),
                (dict(_chain_paid=[{'input': 'ab' * 32, 'ok': True, 'tx': '0x' + '7' * 64}]), lambda i: not i['checkouts'][-1]['paid']),
                (dict(_ledger=[o_open]), lambda i: [x['market_order'] for x in i['open_market_orders']] == ['o-kk']
                 and i['open_market_orders'][0]['age_s'] >= 4 and i['market_read'] == 'ok'),
                (dict(buyer=None, _ledger=[o_open]), lambda i: i['open_market_orders'] == [] and i['market_read'] == 'no_buyer'),
                (dict(_chain_paid=None), lambda i: i['chain_read'] == 'unavailable'),
                (dict(_ledger=None), lambda i: i['market_read'] == 'unavailable')):
            r_ = run(dict(pa, order='t-pp-2', resend=True, **extra), kit)
            assert r_['ok'] and r_.get('reused') and r_['order'] == 't-pp', (extra, r_)
            assert check(r_['payment_info']), (extra, r_['payment_info'])
            assert r_['payment_info']['checkouts'][-1]['resendable'] is True, r_
        s_kk = {'kind': 'settle', 'ts': tnow - 1, 'data': {'order': 'o-kk', 'shop': 'x', 'sealed': 'y'}}
        for led in ([dict(o_open, data=dict(o_open['data'], buyer='남-1'))],          # another buyer
                    [dict(o_open, data=dict(o_open['data'], expires=tnow - 1))],      # expired
                    [o_open, s_kk],                                                   # settled
                    [dict(o_open, ts=tnow - 3600)]):                                  # before the checkout
            r_ = run(dict(pa, order='t-pp-2', resend=True, _ledger=led), kit)
            assert r_['payment_info']['open_market_orders'] == [], (led, r_)
        st = run({'op': 'status', 'unit': 'u-pp', 'inquiry_task': 't-pp', 'buyer': '김경열-9143', '_ledger': [o_open],
                  '_inventory': pinv, '_chain_paid': [{'input': dg1, 'ok': True, 'tx': PAYTX}]}, kit)
        assert st['ok'] and st['payment_info']['checkouts'][-1]['paid'] and st['payment_info']['open_market_orders'], st
        assert 'checkout_jwt' not in json.dumps(st), st                                        # status signs nothing
        keep_ = [l for l in open(FILES[0]).read().splitlines(True) if '"paid_seen"' not in l]
        open(FILES[0], 'w').writelines(keep_)
        st2 = run({'op': 'status', 'unit': 'u-pp2', 'inquiry_task': 't-pp', '_inventory': pinv}, kit)
        assert [c['order'] for c in st2['payment_info']['checkouts']] == ['t-pp'], st2          # M1: the unit's SKU
        sold_ = run({'op': 'status', 'inquiry_task': 't-pp', '_inventory': dict(pinv, units=[up2])}, kit)
        cs = sold_['payment_info']['checkouts']
        assert len(cs) == 1 and cs[0]['order'] == 't-pp' and not cs[0]['resendable'], sold_
        sale = dict(sealed=True, checkout_digest_hex=dg1, tx_hash=PAYTX)
        sealed_status = {'op': 'status', 'inquiry_task': 't-pp', '_inventory': dict(pinv, units=[up2]), '_chain_paid': None}
        market_paid = run(dict(sealed_status, _sales=[sale]), kit)['payment_info']['checkouts'][0]
        assert market_paid['paid'] and not market_paid['settle_pending'] and not market_paid['resendable'], market_paid
        wrong = run(dict(sealed_status, _sales=[dict(sale, checkout_digest_hex='a'*64)]), kit)
        assert not wrong['payment_info']['checkouts'][0]['paid'], wrong
        other = run(dict(sealed_status, inquiry_task='t-other', buyer='김경열-9143', _sales=[sale]), kit)
        assert not other['payment_info']['checkouts'], other
        wrong_wallet = dict(pinv, wallet='0x' + 'bf' * 20)
        other_bad_inv = run(dict(sealed_status, inquiry_task='t-other', buyer='김경열-9143',
                                 _inventory=wrong_wallet, _sales=[sale]), kit)
        assert not other_bad_inv['payment_info']['checkouts'], other_bad_inv
        own_bad_inv = run(dict(sealed_status, buyer='김경열-9143', _inventory=wrong_wallet, _sales=[sale],
                               _ledger=[o_open]), kit)['payment_info']
        assert own_bad_inv['checkouts'][0]['paid'] and own_bad_inv['market_read'] == 'no_buyer', own_bad_inv
        assert not own_bad_inv['open_market_orders'], own_bad_inv
        # The sold checkout is discovered from the chain even while a sibling remains live.
        with open(FILES[0], 'a', encoding='utf-8') as f:
            f.write(json.dumps({'event': 'issued', 'ts': tnow - 15, 'order': 'live-sibling', 'unit': 'u-pp2',
                                'sku': 'GPP', 'price': 78675, 'digest_hex': 'a1' * 32, 'holder': 't-pp'}) + '\n')
        mixed = run(dict(sealed_status, _chain_paid=[{'input': dg1, 'ok': True, 'tx': PAYTX}],
                         _ledger=[{'kind': 'settle', 'ts': tnow, 'data': {'order': 't-pp', 'tx_hash': PAYTX}}]), kit)
        sold = next((row for row in mixed['payment_info']['checkouts'] if row['digest_hex'] == dg1), None)
        assert sold and sold['paid'] and not sold['settle_pending'] and not sold['resendable'], mixed
        with open(FILES[0], 'r+', encoding='utf-8') as f:
            keep = [line for line in f if 'live-sibling' not in line and '"paid_seen"' not in line]
            f.seek(0)
            f.writelines(keep)
            f.truncate()
        with open(FILES[0], 'r+', encoding='utf-8') as f:
            before = f.read()
            f.write(json.dumps({'event': 'settled', 'ts': tnow, 'order': 't-pp', 'digest_hex': dg1,
                                'tx_hash': PAYTX}) + '\n')
        try:
            legacy = run(dict(sealed_status, _ledger=[]), kit)['payment_info']['checkouts'][0]
            assert not legacy['paid'] and not legacy['settle_pending'], legacy
        finally:
            with open(FILES[0], 'w', encoding='utf-8') as f:
                f.write(before)
        own_sold = run(dict(sealed_status, buyer='김경열-9143', _sales=[sale], _ledger=[o_open]), kit)['payment_info']
        assert own_sold['checkouts'][0]['paid'] and not own_sold['open_market_orders'], own_sold
        # 12/04 5c7da619: settled on market ledger before 10-min sales.jsonl sync must not report settle_pending: true
        s_sealed = {'kind': 'settle', 'ts': tnow, 'data': {'order': 'o-kk', 'shop': 'https://shop.test', 'sealed': 'h1'}}
        rt_sealed = run({'op': 'status', 'inquiry_task': 't-pp', 'buyer': '김경열-9143',
                         '_inventory': dict(pinv, units=[up2]), '_sales': [],
                         '_chain_paid': [{'input': dg1, 'ok': True, 'tx': PAYTX}],
                         '_ledger': [o_open, s_sealed],
                         '_sealed_settles': {'o-kk': {'order': 'o-kk', 'tx_hash': PAYTX, 'unit': 'u-pp', 'amount': 20000}}}, kit)['payment_info']
        c_rt = rt_sealed['checkouts'][0]
        assert c_rt['paid'] and c_rt['tx_hash'] == PAYTX and not c_rt['settle_pending'] and not c_rt['resendable'], rt_sealed
        assert rt_sealed['market_read'] == 'no_buyer' and not rt_sealed['open_market_orders'], rt_sealed
        # unsealed settle on ledger also clears settle_pending before sales.jsonl sync
        s_pub = {'kind': 'settle', 'ts': tnow, 'data': {'order': 'o-pub', 'tx_hash': PAYTX, 'unit': 'u-pp'}}
        rt_pub = run({'op': 'status', 'inquiry_task': 't-pp', '_inventory': dict(pinv, units=[up2]), '_sales': [],
                      '_chain_paid': [{'input': dg1, 'ok': True, 'tx': PAYTX}], '_ledger': [s_pub]}, kit)['payment_info']['checkouts'][0]
        assert rt_pub['paid'] and not rt_pub['settle_pending'], rt_pub
        # unmatched settle or ledger down keeps settle_pending: true (fail safe, never raises)
        s_other = {'kind': 'settle', 'ts': tnow, 'data': {'order': 'o-other', 'shop': 'https://other.test', 'sealed': 'h2'}}
        rt_unmatched = run({'op': 'status', 'inquiry_task': 't-pp', '_inventory': dict(pinv, units=[up2]), '_sales': [],
                            '_chain_paid': [{'input': dg1, 'ok': True, 'tx': PAYTX}],
                            '_ledger': [o_open, s_other], '_sealed_settles': {}}, kit)['payment_info']['checkouts'][0]
        assert rt_unmatched['paid'] and rt_unmatched['settle_pending'] is True, rt_unmatched
        rt_down = run({'op': 'status', 'inquiry_task': 't-pp', '_inventory': dict(pinv, units=[up2]), '_sales': [],
                       '_chain_paid': [{'input': dg1, 'ok': True, 'tx': PAYTX}], '_ledger': None}, kit)['payment_info']['checkouts'][0]
        assert rt_down['paid'] and rt_down['settle_pending'] is True, rt_down
        # same unit settled with a DIFFERENT tx_hash must NOT clear this checkout's settle_pending
        other_tx = '0x' + '9' * 64
        rt_diff_tx = run({'op': 'status', 'inquiry_task': 't-pp', '_inventory': dict(pinv, units=[up2]), '_sales': [],
                          '_chain_paid': [{'input': dg1, 'ok': True, 'tx': PAYTX}],
                          '_ledger': [o_open, s_sealed],
                          '_sealed_settles': {'o-kk': {'order': 'o-kk', 'tx_hash': other_tx, 'unit': 'u-pp'}}}, kit)['payment_info']['checkouts'][0]
        assert rt_diff_tx['paid'] and rt_diff_tx['settle_pending'] is True, rt_diff_tx
        # review I1: settle row missing tx_hash must NOT match a paid checkout by unit alone; settle_sent tx mismatch must stay pending
        rt_notx = run({'op': 'status', 'inquiry_task': 't-pp', '_inventory': dict(pinv, units=[up2]), '_sales': [],
                       '_chain_paid': [{'input': dg1, 'ok': True, 'tx': PAYTX}],
                       '_ledger': [{'kind': 'settle', 'ts': tnow, 'data': {'order': 'o-notx', 'unit': 'u-pp'}}]}, kit)['payment_info']['checkouts'][0]
        assert rt_notx['paid'] and rt_notx['settle_pending'] is True, rt_notx
        keep_ = [l for l in open(FILES[0]).read().splitlines(True) if '"paid_seen"' not in l]
        open(FILES[0], 'w').writelines(keep_)
        # review I1 (settle_sent tx_hash mismatch) & I2 (SEALED_CHECK_MAX cap across direct+ledger probes) & I3 (shared ledger cache)
        g_rt = run.__globals__
        orig_mt, orig_ss = g_rt['market_tail'], g_rt['sealed_settle']
        try:
            # I1: settle_sent carries PAYTX, sealed returns other_tx for same order -> stays settle_pending
            ss_rows = [{'event': 'issued', 'ts': tnow - 20, 'order': 't-ss1', 'unit': 'u-pp', 'sku': 'GPP',
                        'price': 78675, 'digest_hex': 'aa' * 32, 'holder': 't-ss1', 'buyer': '김경열-9143'},
                       {'event': 'settle_sent', 'ts': tnow - 10, 'order': 't-ss1', 'digest_hex': 'aa' * 32, 'tx_hash': PAYTX}]
            pi_mm = g_rt['payment_info'](kit, {'inquiry_task': 't-ss1', '_ledger': [],
                                               '_sealed_settles': {'t-ss1': {'order': 't-ss1', 'tx_hash': other_tx}}},
                                         ss_rows, [ss_rows[0]], tnow)
            assert pi_mm['checkouts'][0]['settle_pending'] is True, pi_mm
            pi_ok = g_rt['payment_info'](kit, {'inquiry_task': 't-ss1', '_ledger': [], '_chain_paid': None,
                                               '_sealed_settles': {'t-ss1': {'order': 't-ss1', 'tx_hash': PAYTX}}},
                                         ss_rows, [ss_rows[0]], tnow)
            # review r2 I1 & r3 I1: confirmed settle_sent with chain down marks paid=True, settle_pending=False, resendable=False;
            # A successful market receipt for one transfer does not clear other known or attempted transfers.
            c_ok = pi_ok['checkouts'][0]
            assert c_ok['paid'] is True and c_ok['tx_hash'] == PAYTX and c_ok['settle_pending'] is False and c_ok['resendable'] is False, pi_ok
            second_tx = '0x' + '7' * 64
            dup_rows = [ss_rows[0],
                        {'event': 'paid_seen', 'ts': tnow - 15, 'order': 't-ss1', 'digest_hex': 'aa' * 32, 'tx_hash': other_tx},
                        {'event': 'settle_sent', 'ts': tnow - 10, 'order': 't-ss1', 'digest_hex': 'aa' * 32, 'tx_hash': second_tx}]
            pi_dup = g_rt['payment_info'](kit, {'inquiry_task': 't-ss1', '_ledger': [], '_chain_paid': None,
                                                '_sealed_settles': {'t-ss1': {'order': 't-ss1', 'tx_hash': second_tx}}},
                                          dup_rows, [ss_rows[0]], tnow)
            c_dup = pi_dup['checkouts'][0]
            assert c_dup['paid'] is True and c_dup['tx_hash'] == second_tx and c_dup['settle_pending'] is True and c_dup['resendable'] is False, pi_dup
            # A later retry must not erase an earlier still-open transfer.
            third_tx = '0x' + '8' * 64
            trip_rows = dup_rows + [dict(dup_rows[-1], tx_hash=third_tx)]
            trip_args = {'inquiry_task': 't-ss1', '_ledger': [], '_chain_paid': None,
                         '_sealed_settles': {'t-ss1': {'order': 't-ss1', 'tx_hash': second_tx}}}
            trip = g_rt['payment_info'](kit, trip_args, trip_rows, [trip_rows[0]], tnow)['checkouts'][0]
            assert trip['tx_hash'] == second_tx and trip['settle_pending'], trip
            wrong_order = dict(trip_args, _sealed_settles={'t-ss1': {'order': 'other', 'tx_hash': second_tx}})
            assert g_rt['payment_info'](kit, wrong_order, trip_rows, [trip_rows[0]], tnow)['checkouts'][0]['settle_pending']
            # The digest proves a payment independently of another transfer's local settle attempt.
            market_a = {'kind': 'settle', 'ts': tnow - 2, 'data': {'order': 'public-order', 'tx_hash': other_tx}}
            cross = g_rt['payment_info'](kit, dict(trip_args, _sealed_settles={}, _ledger=[market_a]),
                                         trip_rows, [trip_rows[0]], tnow)['checkouts'][0]
            assert cross['tx_hash'] == other_tx and cross['settle_pending'], cross
            # A locally reused order ID is not evidence for another issued digest, even if only that digest is queried.
            other_issue = dict(ss_rows[0], digest_hex='bb' * 32)
            for attempt in (trip_rows[-2], dict(trip_rows[-2], digest_hex=None)):
                reused = [ss_rows[0], other_issue, attempt]
                isolated = g_rt['payment_info'](kit, trip_args, reused, [other_issue], tnow)['checkouts'][0]
                assert not isolated['paid'] and not isolated['settle_pending'], isolated
            # Order-only historical payments hold retries until the payment can be attributed.
            legacy_payment = {'kind': 'paid_unsettled', 'checkout_order': other_issue['order'], 'tx_hash': second_tx}
            for digest in (None, other_issue['digest_hex']):
                entry = dict(legacy_payment, checkout_digest_hex=digest)
                checkout = g_rt['payment_info'](kit, dict(trip_args, _sealed_settles={}, _payments=[entry]),
                                                [ss_rows[0], other_issue], [other_issue], tnow)['checkouts'][0]
                assert checkout['paid'] is bool(digest) and checkout['resendable'] is False, checkout
                assert checkout['payment_unattributed'] is (digest is None), checkout
            # I2: direct settle_sent probes obey SEALED_CHECK_MAX (8)
            ss_calls = []
            def count_ss(k, a, o, timeout=8):
                ss_calls.append(o)
                return None
            g_rt['sealed_settle'] = count_ss
            many_rows, many_prior = [], []
            for idx in range(10):
                dgx = f'{idx:064x}'
                ox = f't-many-{idx}'
                ir = {'event': 'issued', 'ts': tnow - 20, 'order': ox, 'unit': f'u-m{idx}', 'sku': 'GPP',
                      'price': 78675, 'digest_hex': dgx, 'holder': 't-many'}
                many_rows += [ir, {'event': 'settle_sent', 'ts': tnow - 10, 'order': ox, 'digest_hex': dgx}]
                many_prior.append(ir)
            g_rt['payment_info'](kit, {'inquiry_task': 't-many', '_ledger': []}, many_rows, many_prior, tnow)
            assert len(ss_calls) == g_rt['SEALED_CHECK_MAX'], ss_calls
            # I3: payment_info_with_history shares one market_tail across live + history (success and failure)
            g_rt['sealed_settle'] = orig_ss
            mt_calls = []
            def count_mt(k, a, t0, nw, budget=10):
                mt_calls.append(t0)
                return orig_mt(k, a, t0, nw, budget=budget)
            g_rt['market_tail'] = count_mt
            live_r = {'event': 'issued', 'ts': tnow - 5, 'order': 't-lh-2', 'unit': 'u-pp2', 'sku': 'GPP',
                      'price': 78675, 'digest_hex': 'bb' * 32, 'holder': 't-lh', 'buyer': '김경열-9143'}
            hist_r = {'event': 'issued', 'ts': tnow - 30, 'order': 't-lh-1', 'unit': 'u-pp', 'sku': 'GPP',
                      'price': 78675, 'digest_hex': 'cc' * 32, 'holder': 't-lh', 'buyer': '김경열-9143'}
            lh_rows = [hist_r, {'event': 'paid_seen', 'ts': tnow - 20, 'order': 't-lh-1', 'digest_hex': 'cc' * 32, 'tx_hash': PAYTX}, live_r]
            cov_row = {'seq': 1, 'kind': 'noop', 'ts': tnow - 60, 'data': {}}
            lh_res = g_rt['payment_info_with_history'](
                kit, {'inquiry_task': 't-lh', 'buyer': '김경열-9143', '_ledger': [cov_row, o_open, s_sealed],
                      '_sealed_settles': {'o-kk': {'order': 'o-kk', 'tx_hash': PAYTX}}},
                lh_rows, [live_r], [hist_r], tnow)
            assert len(mt_calls) == 1, mt_calls
            hist_c = next(c for c in lh_res['checkouts'] if c['order'] == 't-lh-1')
            assert hist_c['paid'] and not hist_c['settle_pending'], lh_res
            mt_calls.clear()
            lh_fail = g_rt['payment_info_with_history'](
                kit, {'inquiry_task': 't-lh', 'buyer': '김경열-9143', '_ledger': None},
                lh_rows, [live_r], [hist_r], tnow)
            assert len(mt_calls) == 1 and lh_fail['market_read'] == 'unavailable', (mt_calls, lh_fail)
            # review r2 I2 & I3: without buyer, live + history still shares one market_tail when page covers history; with buyer, live's t0 is never widened by history
            mt_calls.clear()
            lh_nb = g_rt['payment_info_with_history'](
                kit, {'inquiry_task': 't-lh', '_chain_paid': [{'input': 'bb' * 32, 'ok': True, 'tx': other_tx}],
                      '_ledger': [cov_row, o_open, s_sealed], '_sealed_settles': {'o-kk': {'order': 'o-kk', 'tx_hash': PAYTX}}},
                lh_rows, [live_r], [hist_r], tnow)
            assert len(mt_calls) == 1 and mt_calls[0] == live_r['ts'], (mt_calls, lh_nb)
            mt_calls.clear()
            lh_t0 = g_rt['payment_info_with_history'](
                kit, {'inquiry_task': 't-lh', 'buyer': '김경열-9143', '_ledger': [cov_row, o_open]},
                lh_rows, [live_r], [hist_r], tnow)
            assert mt_calls[0] == live_r['ts'] and lh_t0['market_read'] == 'ok', (mt_calls, lh_t0)
        finally:
            g_rt['market_tail'], g_rt['sealed_settle'] = orig_mt, orig_ss
        # Reused order IDs make legacy order-only payment evidence ambiguous; never re-send that checkout.
        with open(FILES[0], 'r+', encoding='utf-8') as fp:
            prior_log = fp.read()
            issuance = next(row for row in map(json.loads, prior_log.splitlines())
                            if row.get('event') == 'issued' and row.get('digest_hex') == dg1)
            fp.write(json.dumps(dict(issuance, digest_hex='aa' * 32, holder='elsewhere')) + '\n')
        try:
            hold = run(dict(sealed_status, _inventory=pinv, _payments=[
                {'kind': 'paid_unsettled', 'checkout_order': issuance['order'], 'tx_hash': PAYTX}
            ]), kit)['payment_info']['checkouts'][0]
            assert hold['payment_unattributed'] and not hold['paid'] and not hold['resendable'], hold
        finally:
            with open(FILES[0], 'w', encoding='utf-8') as fp:
                fp.write(prior_log)
        assert run({'op': 'status', 'inquiry_task': 't-none'}, kit)['payment_info']['checkouts'] == []
        assert not run({'op': 'status'}, kit)['ok']
        # owner-1555 (12/1 15:14 강원영-9994, 쌀 B 13,351): the same customer came back in a new A2A task 14 s after the
        # checkout and status said no checkout was issued (holder = task only). Their earlier checkouts are found by
        # the name the message claims too (buyer, on the issued row); same_inquiry tells which; only the same inquiry's
        # can be resent. The facts only widen: the one hard rule (already_paid) is the same rule.
        with open(FILES[0]) as f:
            assert '"buyer":"김경열-9143"' in f.read()                                    # the issued row names it
        nb = run({'op': 'status', 'inquiry_task': 't-pp-new', 'buyer': '김경열-9143', '_inventory': pinv, '_ledger': [],
                  '_chain_paid': [{'input': dg1, 'ok': True, 'tx': PAYTX}]}, kit)
        c_ = nb['payment_info']['checkouts']
        assert [c['order'] for c in c_] == ['t-pp'] and c_[0]['same_inquiry'] is False and c_[0]['paid'], nb
        assert c_[0]['resendable'] is False and nb['payment_info']['chain_read'] == 'ok', nb
        assert run({'op': 'status', 'inquiry_task': 't-pp-new', 'buyer': '남-1', '_inventory': pinv},
                   kit)['payment_info']['checkouts'] == []                                  # another name: nothing
        assert run({'op': 'status', 'inquiry_task': 't-pp-new', '_inventory': pinv},
                   kit)['payment_info']['checkouts'] == []                                  # no name: the task only
        own = run({'op': 'status', 'inquiry_task': 't-pp', 'buyer': '김경열-9143', '_inventory': pinv}, kit)
        assert own['payment_info']['checkouts'][0]['same_inquiry'] is True, own
        nbc = run(dict(pa, order='t-new', inquiry_task='t-pp-new', task='t-pp-new',
                       _chain_paid=[{'input': dg1, 'ok': True, 'tx': PAYTX}]), kit)
        assert nbc.get('code') == 'already_paid' and nbc['order'] == 't-pp' and nbc['tx_hash'] == PAYTX, nbc
        keep_ = [l for l in open(FILES[0]).read().splitlines(True) if '"paid_seen"' not in l]
        open(FILES[0], 'w').writelines(keep_)
        nbr = run(dict(pa, order='t-new', inquiry_task='t-pp-new', task='t-pp-new', resend=True), kit)
        assert nbr.get('code') == 'resend_unavailable', nbr                               # another task's: not resent
        assert [c['same_inquiry'] for c in nbr['payment_info']['checkouts']] == [False], nbr
        # review owner-1555 I1: the unit is held by this customer's own unpaid checkout from the other task: said so
        oh = run(dict(pa, order='t-new', inquiry_task='t-pp-new', task='t-pp-new', _inventory=dict(pinv, units=[up])), kit)
        assert oh.get('code') == 'unit_held' and oh.get('own_other') is True and oh.get('own_order') == 't-pp', oh
        oh2 = run(dict(pa, order='t-new', inquiry_task='t-pp-new', task='t-pp-new', buyer='남-1',
                       _inventory=dict(pinv, units=[up])), kit)
        assert oh2.get('code') == 'unit_held' and 'own_other' not in oh2, oh2                 # another name: as before
        # r2 M1: a hold by this same task (its REISSUE_SPAN run out) is never called another conversation's
        g_h = run.__globals__
        span0 = g_h['REISSUE_SPAN']
        g_h['REISSUE_SPAN'] = -1
        try:
            oh3 = run(dict(pa, order='t-pp-9', _inventory=dict(pinv, units=[up])), kit)
        finally:
            g_h['REISSUE_SPAN'] = span0
        assert 'own_other' not in oh3, oh3
        # an older issued row without buyer is found by its task only (as before)
        lines_ = open(FILES[0]).read().splitlines(True)
        nob = [l.replace(',"buyer":"김경열-9143"', '') if '"order":"t-pp"' in l and '"issued"' in l else l for l in lines_]
        open(FILES[0], 'w').writelines(nob)
        assert run({'op': 'status', 'inquiry_task': 't-pp-new', 'buyer': '김경열-9143', '_inventory': pinv},
                   kit)['payment_info']['checkouts'] == []
        open(FILES[0], 'w').writelines(lines_)
        assert sum(1 for l in open(FILES[0]) if '"issued"' in l) == n_issued      # none of these issued anything
        g_ = run.__globals__
        clock0 = g_['time']

        class Clock:                                                          # the resend 30 s later
            def __init__(self, t):
                self.t = t

            def time(self):
                return float(self.t)

            def __getattr__(self, k):
                return getattr(clock0, k)
        iat1 = p1['payload']['iat']
        g_['time'] = Clock(iat1 + 30)
        try:
            again = run(dict(pa, order='t-pp-2', price=None, resend=True), kit)  # the model asks for the same one
            assert again['ok'] and again.get('reused') and again['order'] == 't-pp', again
            assert again['checkout_jwt'] == p1['checkout_jwt'] and again['payload']['iat'] == iat1, again
            assert '새 서명이 아님' in again['reissue']['note'], again
            assert sum(1 for l in open(FILES[0]) if '"issued"' in l) == n_issued  # no -2 row
            other = run(dict(pa, order='t-pp-3', resend=True, price=80000), kit)  # other terms: not the same one
            assert other.get('code') == 'resend_unavailable' and other['payment_info'], other
            new = run(dict(pa, order='t-pp-2'), kit)                              # no resend asked: the model decided
            assert new['ok'] and not new.get('reused') and new['order'] == 't-pp-2' and new['payload']['iat'] == iat1 + 30, new
            assert [c['order'] for c in new['payment_info']['checkouts']] == ['t-pp'], new
            g_['time'] = Clock(iat1 + 30 + 125)                                   # past RESEND_SPAN of the last
            late = run(dict(pa, order='t-pp-3', price=None, resend=True), kit)
            assert late.get('code') == 'resend_unavailable', late
            assert [c['resendable'] for c in late['payment_info']['checkouts']] == [False, False], late
            assert late['payment_info']['chain_read'] == 'ok', late
            g_['time'] = Clock(iat1 + 500)                                        # I3: t-pp is older than the window
            part = run(dict(pa, order='t-pp-3', price=None, resend=True), kit)
            assert part['payment_info']['chain_read'] == 'partial', part
        finally:
            g_['time'] = clock0
        assert run(dict(pa, unit='u-pp2', order='t-r0', inquiry_task='t-r0', task='t-r0', resend=True), kit).get('code') \
            == 'resend_unavailable'                                                # nothing earlier to resend
        # I2: a sold unit (gone from the inventory) never blocks the next unit of the SKU for the inquiry
        sold = run(dict(pa, unit='u-pp2', order='t-pp-5', price=80000, _inventory=dict(pinv, units=[up2]),
                        _chain_paid=[{'input': dg1, 'ok': True, 'tx': PAYTX}]), kit)
        assert sold['ok'] and sold['order'] == 't-pp-5', sold
        # another unit while the first is paid: issued, the facts with it (the model decides)
        sib = run(dict(pa, unit='u-pp2', order='t-pp-7', price=80000, resend=True), kit)
        assert sib['ok'] and sib.get('reused') and sib['order'] == 't-pp-5', sib
        up3 = dict(up, unit='u-pp3', cert={'unit': 'u-pp3', 'grade': 'B'})       # u-pp2 is held by t-pp-5 now
        first_only = run(dict(pa, unit='u-pp3', order='t-q1', inquiry_task='t-q', task='t-q', _chain_paid=None,
                              _ledger=None, _inventory=dict(pinv, units=[up, up2, up3])), kit)
        assert first_only['ok'], first_only                                       # no earlier checkout: no check
        # the real data: the issued rows of 62e52c37 and its -2, the -2 refused now
        rows_ = [{'event': 'issued', 'ts': 1796095130, 'order': '62e52c37', 'unit': 'u-370e4b80770a', 'sku': 'G0746760c',
                  'price': 2392, 'grade': 'C', 'warranty_hours': 0, 'digest_hex': '035486e6', 'holder': '62e52c37'}]
        pr = run.__globals__['_prior_checkouts'](rows_, '62e52c37', 'G0746760c', 1796095174)
        assert [x['order'] for x in pr] == ['62e52c37'], pr
        assert run.__globals__['_prior_checkouts'](rows_, '62e52c37', 'G0746760c', 1796095130 + 901) == []
        assert run.__globals__['_prior_checkouts'](rows_ + [{'event': 'delivery_waived', 'digest_hex': '035486e6'}],
                                                   '62e52c37', 'G0746760c', 1796095174) == []
        led_ = [{'kind': 'order', 'ts': 1796095152.004, 'data': {'order': 'o-b62d9cd8a3b3', 'buyer': '김경열-9143',
                                                                 'expires': 1796095751}}]
        assert run.__globals__['PAY_SCAN_WINDOW'] < run.__globals__['PAY_SCAN_MAX']   # about one block a second
        # r1 M4: the chain and ledger reads themselves, with a fake RPC / HTTP
        g = run.__globals__
        rpc0, http0 = g['_rpc'], g['_http']

        class LiveKit:
            testing = False

            def address(self, role):
                return '0x' + 'ae' * 20
        me = '0x' + 'ae' * 20
        T0 = 1796095100
        def blk(n):                                   # block n at T0 + n, one tx to us at 30 (ok) and 31 (failed)
            txs = []
            if n in (30, 31, 32):
                txs.append({'hash': '0x%064x' % n, 'to': me if n != 32 else '0x' + '11' * 20,
                            'input': '0x' + ('dd' * 32 if n != 33 else '')})
            return {'number': hex(n), 'timestamp': hex(T0 + n), 'transactions': txs}
        calls = []
        def fake_rpc(cs, timeout=10):
            calls.append(cs)
            out = []
            for m, p in cs:
                if m == 'eth_blockNumber':
                    out.append(hex(120))
                elif m == 'eth_getBlockByNumber':
                    out.append(blk(int(p[0], 16)))
                else:
                    out.append({'status': '0x1' if p[0] == '0x%064x' % 30 else '0x0'})
            return out
        g['_rpc'] = fake_rpc
        try:
            got = g['chain_paid'](LiveKit(), {}, {'dd' * 32}, T0 + 40)
            assert [x['tx'] for x in got] == ['0x%064x' % 30], got              # 31 failed, 32 not to us
            assert len([c for c in calls if c[0][0] == 'eth_getBlockByNumber']) == 2, calls   # 120..21: stops past t0
            try:
                g['chain_paid'](LiveKit(), {}, {'dd' * 32}, T0 - 1000)            # head 120: never reaches
                raise AssertionError('must raise')
            except RuntimeError:
                pass
            g['_rpc'] = lambda cs, timeout=10: [None for _ in cs] if cs[0][0] != 'eth_blockNumber' else [hex(120)]
            try:
                g['chain_paid'](LiveKit(), {}, {'dd' * 32}, T0 + 40)               # a block not readable
                raise AssertionError('must raise')
            except RuntimeError:
                pass
        finally:
            g['_rpc'] = rpc0
        def fake_http(pages):
            def h(kit_, method, path, body=None, auth=True, timeout=None):
                assert timeout is not None and 0 < timeout <= 8, timeout
                return pages.get(path, (0, None))
            return h
        nowt = 1796095200.0
        tail = [{'seq': i, 'ts': nowt - 600 + i, 'kind': 'x', 'data': {}} for i in range(500)]
        try:
            g['_http'] = fake_http({'/api/ledger?after=-500': (200, tail)})
            assert len(g['market_tail'](LiveKit(), {}, nowt - 500, nowt)) == 500
            import threading
            from types import SimpleNamespace
            unblock, finished = threading.Event(), threading.Event()
            waits = []
            def late_http(*a, **kw):
                unblock.wait(5)
                return 200, tail
            def controlled_wait(timeout):
                waits.append(timeout)
                return False                       # drive the wait timeout without a wall-clock threshold
            g['_http'] = late_http
            real_threading, real_time = g['threading'], g['time']
            g['threading'] = SimpleNamespace(Thread=threading.Thread,
                                             Event=lambda: SimpleNamespace(wait=controlled_wait, set=finished.set))
            g['time'] = SimpleNamespace(monotonic=lambda: 100.0)
            try:
                try:
                    g['market_tail'](LiveKit(), {}, nowt - 500, nowt, budget=0.05)
                    raise AssertionError('late response accepted')
                except RuntimeError as e:
                    assert str(e) == 'ledger read out of time', e
                assert len(waits) == 1 and abs(waits[0] - 0.05) < 1e-9, waits
            finally:
                unblock.set()
                assert finished.wait(5)
                assert g['_LEDGER_READ_SLOT'].acquire(timeout=1)
                g['_LEDGER_READ_SLOT'].release()
                g['threading'], g['time'] = real_threading, real_time
            old = [dict(r, ts=r['ts'] - 90000) for r in tail]
            allp = {f'/api/ledger?after=-{k}': (200, tail) for k in (500, 1000, 1500, 2000)}
            for bad in ({'/api/ledger?after=-500': (200, old)}, {'/api/ledger?after=-500': (200, {'rows': []})},
                        {'/api/ledger?after=-500': (500, None)}, allp):
                g['_http'] = fake_http(bad)
                try:
                    g['market_tail'](LiveKit(), {}, nowt - 5000, nowt)          # stale / not a list / down / short
                    raise AssertionError(('must raise', list(bad.values())[0][0]))
                except RuntimeError:
                    pass
            # review r3 I2: real non-testing page-range cache — when no-buyer live covers [nowt-100..nowt]
            # and older history needs nowt-300, market_tail extends with ?after=-1000 without repeating ?after=-500.
            http_seen = []
            page500 = [{'seq': 500 + i, 'ts': nowt - 100 + i * 0.2, 'kind': 'x', 'data': {}} for i in range(500)]
            hist_settle_tx = '0x' + '6' * 64
            live_paid_tx = '0x' + '5' * 64
            page1000 = [{'seq': i, 'ts': nowt - 400 + i * 0.6, 'kind': 'x', 'data': {}} for i in range(500)]
            page1000[200] = {'seq': 200, 'ts': nowt - 280, 'kind': 'settle',
                             'data': {'order': 'o-hist-pub', 'tx_hash': hist_settle_tx, 'unit': 'u-h'}}
            def rec_http(kit_, method, path, body=None, auth=True, timeout=None):
                http_seen.append(path)
                if path == '/api/ledger?after=-500':
                    return (200, page500)
                if path == '/api/ledger?after=-1000':
                    return (200, page1000)
                return (404, None)
            orig_cp, orig_lines, orig_log = g['chain_paid'], g['_lines'], g['_log']
            try:
                g['_http'] = rec_http
                g['chain_paid'] = lambda k, a, ds, t, **kw: [{'tx': live_paid_tx, 'input': '11' * 32}] if '11' * 32 in ds else []
                g['_lines'] = lambda p: []
                g['_log'] = lambda k, row: None
                lr_live = {'event': 'issued', 'ts': nowt - 20, 'order': 'o-lv', 'unit': 'u-l', 'sku': 'GPP',
                           'price': 10000, 'digest_hex': '11' * 32, 'holder': 't-pg'}
                lr_hist = {'event': 'issued', 'ts': nowt - 300, 'order': 'o-hs', 'unit': 'u-h', 'sku': 'GPP',
                           'price': 10000, 'digest_hex': '22' * 32, 'holder': 't-pg'}
                lr_rows = [lr_hist,
                           {'event': 'paid_seen', 'ts': nowt - 290, 'order': 'o-hs', 'digest_hex': '22' * 32, 'tx_hash': hist_settle_tx},
                           lr_live]
                pg_res = g['payment_info_with_history'](LiveKit(), {'inquiry_task': 't-pg'}, lr_rows, [lr_live], [lr_hist], nowt)
                assert http_seen == ['/api/ledger?after=-500', '/api/ledger?after=-1000'], http_seen
                hc = next(c for c in pg_res['checkouts'] if c['order'] == 'o-hs')
                assert hc['paid'] is True and hc['settle_pending'] is False, pg_res
                # When page 1 already covers history (nowt-50), ?after=-500 is called once and ?after=-1000 is not needed.
                http_seen.clear()
                # A failed older page prevents claiming complete open orders, not using a verified settle row.
                orig_page500 = page500[-1]
                page500[-1] = dict(orig_page500, kind='settle', data={'order': 'market-live', 'tx_hash': live_paid_tx})
                g['_http'] = fake_http({'/api/ledger?after=-500': (200, page500), '/api/ledger?after=-1000': (503, None)})
                older_live = dict(lr_live, ts=nowt - 200, buyer='test-buyer')
                evidence = g['payment_info'](LiveKit(), {'inquiry_task': 't-pg', 'buyer': 'test-buyer'},
                                             [older_live], [older_live], nowt)
                assert evidence['market_read'] == 'unavailable' and not evidence['checkouts'][0]['settle_pending'], evidence
                page500[-1] = orig_page500
                g['_http'] = rec_http
                lr_hist2 = dict(lr_hist, ts=nowt - 50)
                pg_res2 = g['payment_info_with_history'](LiveKit(), {'inquiry_task': 't-pg'}, lr_rows, [lr_live], [lr_hist2], nowt)
                assert http_seen == ['/api/ledger?after=-500'], (http_seen, pg_res2)
            finally:
                g['chain_paid'], g['_lines'], g['_log'] = orig_cp, orig_lines, orig_log
        finally:
            g['_http'] = http0
        oo = run.__globals__['_open_orders'](led_, '김경열-9143', 1796095130, 1796095174)
        assert [x['order'] for x in oo] == ['o-b62d9cd8a3b3'], oo
        # pending-1540 (12/02 15:16 장정열 실큰두부: 단골가 3,370 named, another unit signed at 3,550): a regular price named
        # to this buyer for the SKU and grade is the price signed; another unit only when its own floor allows it
        tn = time.time()
        ro = {'unit': 'u-ro1', 'sku': 'Gro', 'name': '두부', 'kind': 'food', 'cost': 45000, 'grade': 'B', 'expires_at': None,
              'cert': {'unit': 'u-ro1', 'grade': 'B'}}
        rx = dict(ro, unit='u-ro2', cost=59634, cert={'unit': 'u-ro2', 'grade': 'B'})       # floor 66,680
        ry = dict(ro, unit='u-ro3', cost=59634, cert={'unit': 'u-ro3', 'grade': 'B'})
        def offer(price, unit, ago=60, who='장정열-59c6', grade='B'):
            with open('logs/regular-offers.test.jsonl', 'a', encoding='utf-8') as f:
                f.write(json.dumps({'ts': int(tn - ago), 'customer': who, 'sku': 'Gro', 'unit': unit, 'grade': grade,
                                    'price': price, 'floor': 0}) + '\n')
        rinv = dict(inv, units=[ro, rx, ry])
        ra = dict(a, unit='u-ro2', price=78675, buyer='장정열-59c6', _inventory=rinv)
        offer(70000, 'u-ro1')
        r1 = run(dict(ra, order='o-ro1', inquiry_task='t-ro1', task='t-ro1'), kit)
        assert r1['ok'] and r1['payload']['price'] == 70000 and r1['payload']['unit'] == 'u-ro2', r1
        assert '단골가 70,000' in json.dumps(r1, ensure_ascii=False), r1
        r2 = run(dict(ra, order='o-ro2', inquiry_task='t-ro2', task='t-ro2', buyer='다른손님-0001'), kit)
        assert r2['ok'] and r2['payload']['price'] == 78675 and 'regular_offer' not in json.dumps(r2), r2
        r3 = run(dict(ra, order='o-ro3', inquiry_task='t-ro3', task='t-ro3', price=69000), kit)   # already under it
        assert r3['ok'] and r3['payload']['price'] == 69000, r3
        offer(60000, 'u-ro4')                                   # under the asked unit's floor: the offered unit is signed
        ro4 = dict(ro, unit='u-ro4', cert={'unit': 'u-ro4', 'grade': 'B'})
        rz = dict(rx, unit='u-ro5', cert={'unit': 'u-ro5', 'grade': 'B'})
        rw = dict(rx, unit='u-ro6', cert={'unit': 'u-ro6', 'grade': 'B'})
        r4 = run(dict(ra, unit='u-ro5', order='o-ro4', inquiry_task='t-ro4', task='t-ro4',
                      _inventory=dict(inv, units=[ro4, rz])), kit)
        assert r4['ok'] and (r4['payload']['price'], r4['payload']['unit']) == (60000, 'u-ro4'), r4
        assert 'u-ro5' in json.dumps(r4, ensure_ascii=False) and 'unit_floor' in json.dumps(r4), r4   # review r1 I1: said
        rq = dict(rx, unit='u-ro8', cert={'unit': 'u-ro8', 'grade': 'B'})
        r4b = run(dict(ra, unit='u-ro8', order='o-ro4b', inquiry_task='t-ro4', task='t-ro4',
                       _inventory=dict(inv, units=[ro4, rz, rq])), kit)   # review r1 I1: the same inquiry's 2nd unit
        assert r4b['ok'] and r4b['payload']['unit'] != 'u-ro4', r4b
        r4c = run(dict(ra, unit='u-ro4', price=60000, order='o-ro4c', inquiry_task='t-ro4', task='t-ro4 again',
                       _inventory=dict(inv, units=[ro4, rz, rq])), kit)   # review r2 I1: the offer's unit again, as told
        assert r4c['ok'] and r4c.get('duplicate_of') in ('o-ro4', 'o-ro4b'), r4c   # flagged (the latest one is named)
        r5 = run(dict(ra, unit='u-ro6', order='o-ro5', inquiry_task='t-ro5', task='t-ro5',
                      _inventory=dict(inv, units=[ro4, rw])), kit)  # offered unit held by o-ro4: as asked
        assert r5['ok'] and (r5['payload']['price'], r5['payload']['unit']) == (78675, 'u-ro6'), r5
        rd = dict(rx, sku='Grd', unit='u-rd1', cert={'unit': 'u-rd1', 'grade': 'B'})    # review r3 M1: pins r2 I1
        with open('logs/regular-offers.test.jsonl', 'a', encoding='utf-8') as f:
            f.write(json.dumps({'ts': int(tn - 60), 'customer': '장정열-59c6', 'sku': 'Grd', 'unit': 'u-rd1', 'grade': 'B',
                                'price': 70000, 'floor': 0}) + '\n')
        d1 = run(dict(ra, unit='u-rd1', order='o-rd1', inquiry_task='t-rd', task='t-rd', _inventory=dict(inv, units=[rd])), kit)
        d2 = run(dict(ra, unit='u-rd1', order='o-rd2', inquiry_task='t-rd', task='t-rd 2', _inventory=dict(inv, units=[rd])), kit)
        assert d1['ok'] and d1['payload']['price'] == 70000 and 'duplicate_of' not in d1, d1
        assert d2['ok'] and d2.get('duplicate_of') == 'o-rd1', d2                       # same unit, same inquiry: flagged
        rs = dict(ro, unit='u-ro9', cert={'unit': 'u-ro9', 'grade': 'B'})            # review r1 M2: offered unit sold,
        ra2 = dict(rx, unit='u-roa', cert={'unit': 'u-roa', 'grade': 'B'})           # another one whose floor allows it
        r5b = run(dict(ra, unit='u-roa', order='o-ro5b', inquiry_task='t-ro5b', task='t-ro5b',
                       _inventory=dict(inv, units=[rs, ra2])), kit)
        assert r5b['ok'] and (r5b['payload']['price'], r5b['payload']['unit']) == (60000, 'u-ro9'), r5b
        qp = 'logs/quotes.test.json'                                                  # review r1 M1: no quote stored
        os.remove(qp)
        rt = dict(ro, sku='Grq', unit='u-rq1', cert={'unit': 'u-rq1', 'grade': 'B'})
        with open('logs/regular-offers.test.jsonl', 'a', encoding='utf-8') as f:
            f.write(json.dumps({'ts': int(tn - 60), 'customer': '장정열-59c6', 'sku': 'Grq', 'unit': 'u-rq1', 'grade': 'B',
                                'price': 61000, 'floor': 0}) + '\n')
        r5c = run(dict(ra, unit='u-rq1', order='o-ro5c', inquiry_task='t-ro5c', task='t-ro5c',
                       _inventory=dict(inv, units=[rt])), kit)
        assert r5c['ok'] and r5c['payload']['price'] == 61000, r5c
        assert 'Grq' not in (open(qp, encoding='utf-8').read() if os.path.exists(qp) else ''), 'regular price stored as quote'
        os.remove('logs/regular-offers.test.jsonl')
        offer(70000, 'u-ro1', ago=3 * 3600)                     # older than OFFER_TTL
        offer(70000, 'u-ro1', grade='A')                        # another grade
        rv = dict(rx, unit='u-ro7', cert={'unit': 'u-ro7', 'grade': 'B'})
        r6 = run(dict(ra, unit='u-ro7', order='o-ro6', inquiry_task='t-ro6', task='t-ro6',
                      _inventory=dict(inv, units=[rv])), kit)
        assert r6['ok'] and r6['payload']['price'] == 78675, r6
        return 'ok'
    finally:
        for f in FILES:
            if os.path.exists(f):
                os.remove(f)
