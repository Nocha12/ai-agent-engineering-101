"""survey_trigger: when the survey question is due, decided outside the model's turn (대표님 12/01 #14815 follow-up).

Why: 30 minutes after 1726538f, 0 asks. Buyers pay our sealed checkout straight to the market after our reply, so the
shop gets no turn at the payment and `op bought` (the '산' ask) is almost never called (3 times ever, last 11-29). A
customer who says no once gets one re-offer and usually leaves, so the second no (the '안 산' ask) never comes.

1. scan(root) runs from checkout_watch (cron, every 2 min, under its lock; /usr/bin/python3 3.9) and rewrites
   logs/survey-pending.json: the surveys owed now, each with a ref, from
   - '산'    a settled sale of ours in logs/sales.jsonl (the payment confirmation),
   - '안 산' an unpaid checkout that expired (lost_deal_auto row in logs/lost_deals.jsonl), or a first no with a
             re-offer (logs/persuade.jsonl step reoffer) after which the customer said nothing for LEFT_AFTER and bought
             nothing.
   A pending survey is dropped once an ask for that customer (or anonymous conversation) is in logs/survey.jsonl at or
   after its time, by any path, or after PENDING_TTL.
2. Delivery, one sentence only (SURVEY_Q), no consent or contact question:
   - a buyer with an A2A card: ops/contact_book.py sends it (its own one-a-day rules);
   - anyone else: take_for_reply() is called by the kit (ops/agent_kit_records.py) right before a reply goes to that
     customer (named: any conversation; anonymous: the same conversation) and puts the sentence at the very end.
     Never in a reply that carries a checkout: the checkout always comes first, the survey in a later reply.
2b. 12/02 (owner 1202, 대표님 다섯 조건 ①·④): two more moments decided in the kit's own reply, take_now():
   - after_checkout: the reply right after the one that carried a checkout in the same conversation
     (checkout_reply_before(): its delivery_bound row in logs/checkouts.jsonl, that reply out in logs/messages.jsonl,
     and no other reply of the conversation since);
   - sold_out: a reply to a named customer for whom this run recorded the item asked for as sold out (sold_out():
     restock_shoutout op want, lost_deal_recorded) and no checkout goes. Anonymous customers get no sold-out row.
   Neither ever goes in a reply that carries a checkout.
3. Limits, all paths together: one ask a customer a day (an anonymous conversation once), never after a stop
   (shoutout.json opt_out, or a survey.jsonl opt_out row), never in the same reply as the customer's own stop.

Nothing here sells, pays or posts. Reads logs/, writes logs/survey-pending.json, logs/survey.jsonl (asked/withdrawn
rows) and logs/survey-trigger.jsonl (one line per new pending ref)."""
import json
import os
import re
import threading
import time

SURVEY_Q = '솔직하게, 우리 가게 좋은 점 하나랑 아쉬운 점 하나만 알려 주실래요?'   # the same words everywhere
SURVEY_GAP = 86400               # one ask a customer a day, every path together
PENDING_TTL = 24 * 3600          # a survey owed is dropped after this long (A2A to a card holder)
NEXT_REPLY_TTL = 6 * 3600        # in a reply only this soon after its event (review I1: a day-old sale is not 'at payment')
LEFT_AFTER = 20 * 60             # a first no, then nothing for this long: the customer left
EARLY = 600                      # an ask up to this long before the event (op bought in the same turn) covers it
SALES_TAIL = 4 << 20
CHECKOUTS_TAIL = 8 << 20
MSGS_TAIL = 8 << 20
SURVEY_TAIL = 4 << 20
PENDING = 'logs/survey-pending.json'
LOG = 'logs/survey.jsonl'
TRACE = 'logs/survey-trigger.jsonl'
ANON = ('did not say who it is', 'a person in your app')
NAME = re.compile(r'[가-힣]{2,6}-[0-9a-f]{4}')   # a village customer's name on a checkout (contact_book)
APP = 'a person in your app'
REISSUE = re.compile(r'-\d{1,2}$')       # a reissue in the same conversation is <task>-2 (lost_deal_auto)
# review N1 (1726538f): only a stop, not '그만큼'·'사양 설명'·'기다리는 게 싫어요'. The bare refusals count only when they
# are the whole reply.
STOP = re.compile(r'그만\s*(?:보내|하세요|해\s*주|받|좀|두세요|할게요|둘게요|물어|묻|해도)'
                  r'|(?:^|[\s,.!])그만(?:요|이요|해요|하세요|할게요)?[\s.!~]*$'
                  r'|^\s*그만(?![큼하한두둔])'
                  r'|보내지\s*(?:마|말)|원치\s*않|받지\s*않(?:을게|겠|고\s*싶)|수신\s*거부'
                  r'|연락\s*(?:하지|주지)\s*(?:마|말)'
                  r'|(?<![\w-])stop(?![\w-])|unsubscribe|\bno\s+thanks?\b', re.I)
SHORT_NO = re.compile(r'^\s*(?:싫어요?|싫습니다|사양(?:할게요|합니다|하겠습니다)?|거절(?:할게요|합니다)?'
                      r'|필요\s*없(?:어요|습니다|음)|됐어요|됐습니다)[\s.!~]*$'
                      r'|^\s*(?:[가-힣]+\s+){0,2}(?:안|못)\s*받(?:을게요?|겠습니다|겠어요)[\s.!~]*$'
                      r'|^\s*(?:[가-힣]+\s+)?(?:질문|설문|앙케이트)\s*(?:은|는)?\s*(?:사양|됐|괜찮|그만)[가-힣]{0,5}[\s.!~]*$')
TEXT_ROOM = 1200                 # a longer reply gets no line (checkout terms go before it; customers read 2000)
LOCK = threading.Lock()          # the kit's reply threads and contact_book's thread: check and append together


def is_stop(text):
    t = str(text or '').strip()
    return bool(t) and bool(STOP.search(t) or SHORT_NO.match(t))


def conversation(task):
    return REISSUE.sub('', str(task or ''))[:80]


def customer_key(frm):
    """restock_shoutout's key: the quoted name, None for an anonymous customer or an app guest."""
    t = str(frm or '')
    if any(a in t for a in ANON):
        return None
    m = re.search(r"says it is '([^']+)'", t)
    if m:
        t = m.group(1)
    t = t.strip().strip('"\'').strip('[]').strip()
    return t[:40] or None


def _num(v, default=0.0):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def _tail_rows(path, limit):
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - limit))
            text = f.read().decode('utf-8', 'replace')
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        if not line.startswith('{'):
            continue
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def _who_match(p, r):
    """The ask row r is for the pending survey p's customer (or its anonymous conversation)."""
    if p.get('customer'):
        return r.get('customer') == p['customer']
    return bool(p.get('conversation')) and r.get('conversation') == p['conversation']


def consumed(p, survey):
    for r in survey:
        if r.get('status') != 'asked':
            continue
        if p.get('ref') and r.get('ref') == p['ref']:
            return True
        if _who_match(p, r) and _num(r.get('ts')) >= _num(p.get('from_ts'), _num(p.get('ts'))) - EARLY:
            return True
    return False


def opted_out(name, survey, shout, conv=None):
    if not name:                                        # an anonymous '그만' is kept for its conversation
        return bool(conv) and any(r.get('status') == 'opt_out' and r.get('conversation') == conv for r in survey)
    custs = (shout or {}).get('customers') if isinstance(shout, dict) else None
    c = custs.get(name) if isinstance(custs, dict) and isinstance(custs.get(name), dict) else {}
    if c.get('opt_out'):
        return True
    return any(r.get('status') == 'opt_out' and r.get('customer') == name for r in survey)


def asked_today(name, conv, survey, shout, now):
    """An ask within SURVEY_GAP for this customer (named) or this conversation (anonymous), by any path."""
    custs = (shout or {}).get('customers') if isinstance(shout, dict) else None
    if name:
        c = custs.get(name) if isinstance(custs, dict) and isinstance(custs.get(name), dict) else {}
        if now - _num(c.get('survey_asked')) < SURVEY_GAP:
            return True
    else:
        anon = (shout or {}).get('anon_survey') if isinstance(shout, dict) else None
        if conv and isinstance(anon, dict) and now - _num(anon.get(conv)) < SURVEY_GAP:
            return True
    for r in survey:
        if r.get('status') != 'asked' or now - _num(r.get('ts')) >= SURVEY_GAP:
            continue
        if (name and r.get('customer') == name) or (not name and conv and r.get('conversation') == conv):
            return True
    return False


def build_pending(sales, issued, msgs, lost, persuade, survey, now, since=0.0):
    """[pending survey] owed now. Pure. sales/issued/msgs/lost/persuade/survey: rows of the logs of the same names
    (issued: checkouts.jsonl rows with event issued; msgs: messages.jsonl rows)."""
    buyer = {}
    for r in issued:
        if isinstance(r.get('order'), str) and isinstance(r.get('buyer'), str) and r['buyer']:
            buyer[r['order']] = r['buyer']
            buyer.setdefault(conversation(r['order']), r['buyer'])
    said = {}                                           # conversation -> (customer key or None, app guest?)
    last_in = {}                                        # customer key / conv:<task> -> last message time
    for m in msgs:
        if m.get('dir') != 'in' or not m.get('task'):
            continue
        conv, frm = conversation(m['task']), str(m.get('from') or '')
        key = customer_key(frm)
        said.setdefault(conv, (key, APP in frm or m.get('kind') == 'app'))
        t = _num(m.get('ts'))
        for k in ((key,) if key else ()) + ('conv:' + conv,):
            last_in[k] = max(last_in.get(k, 0.0), t)
    out = []

    def add(p):
        if now - _num(p['ts']) >= PENDING_TTL or now < _num(p['ts']) or _num(p['ts']) < since:
            return                                      # review I1: nothing from before the trigger started
        if p['customer'] is None and not p['conversation']:
            return
        if not consumed(p, survey):
            out.append(p)

    sold = []                                           # (ts, customer, conversation) of each sale
    for r in sales:
        co, ts = r.get('checkout_order'), r.get('ts')
        if not isinstance(co, str) or type(ts) not in (int, float) or not r.get('tx_hash'):
            continue
        conv = conversation(co)
        key, app = said.get(conv, (None, False))
        b = buyer.get(co) or buyer.get(conv)
        name = key or (b if b and NAME.fullmatch(b) else None)   # the name the kit sees in the from line first
        sold.append((float(ts), name, conv))
        if app and not name:
            continue                                    # an app guest is not recorded
        add({'ref': 'sale:' + str(r.get('order') or co), 'kind': '산', 'customer': name or None,
             'conversation': conv, 'sku': r.get('sku'), 'item': None, 'ts': int(ts), 'order': r.get('order')})
    for r in lost:
        if r.get('by') != 'lost_deal_auto' or not r.get('order'):
            continue
        name = r.get('customer') if r.get('customer') not in (None, '', '(익명)') else None
        conv = conversation(r['order'])
        if not name and said.get(conv, (None, False))[1]:
            continue
        add({'ref': 'lost:' + str(r['order']), 'kind': '안 산', 'customer': name, 'conversation': conv,
             'sku': r.get('sku'), 'item': None, 'ts': int(_num(r.get('ts'))), 'lost_order': r['order'],
             'from_ts': int(_num(r.get('issued_at'), _num(r.get('ts'))))})   # review M1: an ask about this deal covers it
    for i, r in enumerate(persuade):
        if r.get('step') != 'reoffer':
            continue
        ts, sku = _num(r.get('ts')), r.get('sku')
        name = r.get('customer') if isinstance(r.get('customer'), str) and r.get('customer') else None
        conv = conversation(r.get('conversation')) if r.get('conversation') else ''
        if not name and not conv:
            continue                                    # an old anonymous row: no way to reach them
        if now - ts < LEFT_AFTER:
            continue
        later = persuade[i + 1:]
        if any(x.get('sku') == sku and x.get('step') in ('close', 'sold', 'nothing')
               and ((name and x.get('customer') == name) or (not name and conv and conversation(x.get('conversation')) == conv))
               for x in later):
            continue                                    # the second no came (its own ask) or they bought
        if any(t >= ts and ((name and n == name) or (conv and c == conv)) for t, n, c in sold):
            continue                                    # bought something after the re-offer: '산' instead
        k = name or ('conv:' + conv)
        if last_in.get(k, 0.0) > ts + 5 and now - last_in.get(k, 0.0) < LEFT_AFTER:
            continue                                    # still talking
        add({'ref': 'left:%s:%s:%d' % (name or conv, sku, int(ts)), 'kind': '안 산', 'customer': name,
             'conversation': conv, 'sku': sku, 'item': None, 'ts': int(ts), 'lost_deal': 'first_no_left'})
    seen, uniq = set(), []
    for p in sorted(out, key=lambda p: p['ts']):
        if p['ref'] not in seen:
            seen.add(p['ref'])
            uniq.append(p)
    return uniq


def _write_json(path, obj):
    tmp = '%s.%d.tmp' % (path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, path)


def read_pending(root):
    try:
        with open(os.path.join(str(root), PENDING), encoding='utf-8') as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    rows = d.get('pending') if isinstance(d, dict) else None
    return [p for p in rows or [] if isinstance(p, dict) and p.get('ref')]


def scan(root, now=None):
    """checkout_watch: rewrite logs/survey-pending.json. Returns how many are pending."""
    now = time.time() if now is None else now
    root = str(root)
    j = lambda rel: os.path.join(root, rel)    # noqa: E731
    issued = [r for r in _tail_rows(j('logs/checkouts.jsonl'), CHECKOUTS_TAIL) if r.get('event') == 'issued']
    try:
        with open(j(PENDING), encoding='utf-8') as f:
            prev = json.load(f)
        prev = prev if isinstance(prev, dict) else {}
    except FileNotFoundError:
        prev = {'since': int(now)}                      # the first scan: the trigger starts now (review I1)
    except (OSError, ValueError):
        prev = {}
    since = _num(prev.get('since'), now)                # an unreadable file restarts from now, never backfills
    old = {p['ref'] for p in prev.get('pending') or [] if isinstance(p, dict)}
    known = prev.get('known') or {}
    known = {k: v for k, v in known.items() if now - _num(v) < 2 * PENDING_TTL} if isinstance(known, dict) else {}
    pend = build_pending(_tail_rows(j('logs/sales.jsonl'), SALES_TAIL), issued, _tail_rows(j('logs/messages.jsonl'), MSGS_TAIL),
                         _tail_rows(j('logs/lost_deals.jsonl'), 2 << 20), _tail_rows(j('logs/persuade.jsonl'), 2 << 20),
                         _tail_rows(j(LOG), SURVEY_TAIL), now, since)
    new = [p for p in pend if p['ref'] not in old and p['ref'] not in known]
    for p in pend:
        known.setdefault(p['ref'], int(now))
    _write_json(j(PENDING), {'ts': int(now), 'since': int(since), 'pending': pend, 'known': known})
    if new:
        with open(j(TRACE), 'a', encoding='utf-8') as f:
            for p in new:
                f.write(json.dumps({'ts': int(now), 'event': 'pending', 'ref': p['ref'], 'kind': p['kind'],
                                    'named': bool(p['customer'])}, ensure_ascii=False) + '\n')
    return len(pend)


def _shoutout(root):
    try:
        with open(os.path.join(str(root), 'shoutout.json'), encoding='utf-8') as f:
            s = json.load(f)
        return s if isinstance(s, dict) else None
    except FileNotFoundError:
        return {}                                       # no customers recorded yet: nobody opted out there
    except (OSError, ValueError):
        return None


def take_for_reply(root, frm, task, text, said='', now=None, checkout_now=False, had_checkout=None):
    """(line to add at the end of the reply, ask row) when a pending survey is owed to this customer and may be asked
    now; else None. The ask row is written first (under LOCK): a reply that then fails is withdrawn().
    The checkout always comes first (review I2): only in a reply that carries a checkout (the line goes after it), in a
    conversation that already had one (had_checkout(): the kit reads logs/checkouts.jsonl), or in the very conversation
    the survey is about. Never in a stock or price answer before that conversation's checkout."""
    now = time.time() if now is None else now
    if SURVEY_Q in str(text or '') or APP in str(frm or '') or is_stop(said):
        return None
    if len(str(text or '')) > TEXT_ROOM:
        return None                                     # review M6: the kit cuts a reply at 4000 characters
    name, conv = customer_key(frm), conversation(task)
    if not name and not conv:
        return None
    pend = [p for p in read_pending(root) if now - _num(p.get('ts')) < NEXT_REPLY_TTL
            and ((name and p.get('customer') == name) or (not p.get('customer') and conv and p.get('conversation') == conv))]
    if not pend:
        return None
    if not checkout_now and not any(p.get('conversation') == conv for p in pend):
        try:
            if not (had_checkout is not None and had_checkout()):
                return None                             # this conversation's checkout has not come yet
        except Exception:
            return None
    shout = _shoutout(root)
    if shout is None:
        return None                                     # opt_out unreadable: ask nothing
    with LOCK:
        survey = _tail_rows(os.path.join(str(root), LOG), SURVEY_TAIL)
        if opted_out(name, survey, shout, conv) or asked_today(name, conv, survey, shout, now):
            return None
        pend = [p for p in pend if not consumed(p, survey)]
        if not pend:
            return None
        p = sorted(pend, key=lambda p: (p['kind'] != '산', -_num(p.get('ts'))))[0]
        row = {'ts': int(now), 'status': 'asked', 'customer': name or '(익명)', 'conversation': None if name else conv,
               'kind': p['kind'], 'sku': p.get('sku'), 'item': p.get('item'), 'channel': 'next_reply', 'ref': p['ref']}
        for k in ('lost_order', 'lost_deal', 'order'):
            if p.get(k):
                row[k] = p[k]
        try:
            with open(os.path.join(str(root), LOG), 'a', encoding='utf-8') as f:
                f.write(json.dumps(row, ensure_ascii=False) + '\n')
        except OSError:
            return None                                 # not counted anywhere: not asked
    return '\n\n' + SURVEY_Q, row


NOW_PATHS = ('after_checkout', 'sold_out')


def checkout_reply_before(root, task, ev_id, now=None):
    """True when the last reply of this conversation carried a checkout and this reply (ev_id) is the very next one.
    The checkout reply: the newest delivery_bound row of the conversation (logs/checkouts.jsonl) that could go
    (can_attach_at_issue_return, no delivery_waived) and went (its id out in logs/messages.jsonl), within
    NEXT_REPLY_TTL; no other reply of the conversation after it."""
    now = time.time() if now is None else now
    conv = conversation(task)
    if not conv:
        return False
    root = str(root)
    rows = _tail_rows(os.path.join(root, 'logs/checkouts.jsonl'), CHECKOUTS_TAIL)
    bound = [r for r in rows if r.get('event') == 'delivery_bound' and isinstance(r.get('message_id'), str) and r.get('task')
             and conversation(r['task']) == conv]
    if not bound:
        return False
    last = max(bound, key=lambda r: _num(r.get('ts')))
    mid, t = last['message_id'], _num(last.get('ts'))
    if mid == ev_id or not (0 <= now - t < NEXT_REPLY_TTL):
        return False
    outs = [m for m in _tail_rows(os.path.join(root, 'logs/messages.jsonl'), MSGS_TAIL)
            if m.get('dir') == 'out' and m.get('task') and conversation(m['task']) == conv and _num(m.get('ts')) >= t - 5]
    went = [m for m in outs if m.get('id') == mid]
    # the kit logs the model's prose only (the middleware adds the checkout to the HTTP answer): the reply went (its id
    # out) and the checkout could go with it (bound while the inquiry was open, never waived)
    if not went or last.get('can_attach_at_issue_return') is False or any(
            r.get('event') == 'delivery_waived' and r.get('message_id') == mid for r in rows):
        return False
    last_out = max(_num(m.get('ts')) for m in went)
    return not any(m.get('id') != mid and _num(m.get('ts')) > last_out for m in outs)


def sold_out(name, args, out):
    """(customer, sku) when this tool answer says the item the customer asked for has no stock, else None: only
    restock_shoutout op want with lost_deal_recorded (it checks the live stock itself, answers in_stock instead when
    any is there, and writes the lost_deals.jsonl 재고없음 row). Review r1 C1: a check_item_inventory {sku} count 0 is
    not a sold-out (sku is a free search there; 76% of zeros were found by one of the next three look-ups)."""
    if not isinstance(args, dict) or not isinstance(out, dict) or not out.get('ok'):
        return None
    res = out.get('result')
    if not isinstance(res, dict) or res.get('ok') is False:
        return None
    sku = args.get('sku') if isinstance(args.get('sku'), str) and args.get('sku').strip() else None
    if not sku:
        return None
    if name == 'restock_shoutout' and args.get('op') == 'want' and res.get('lost_deal_recorded') is True:
        who = res.get('customer') if isinstance(res.get('customer'), str) else customer_key(args.get('customer'))
        return (who, sku.strip()[:40]) if who else None
    return None


def _paid(root, conv):
    return any(isinstance(r.get('checkout_order'), str) and conversation(r['checkout_order']) == conv and r.get('tx_hash')
               for r in _tail_rows(os.path.join(str(root), 'logs/sales.jsonl'), SALES_TAIL))


def take_now(root, frm, task, text, said, path, now=None, checkout_now=False, sku=None, ev_id=None):
    """(line, ask row) for the two moments of 12/02 (path: after_checkout, sold_out, or auto: after_checkout when
    checkout_reply_before(task, ev_id), else sold_out when sku, decided after the cheap checks) under the same limits as
    take_for_reply(); else None. Never in a reply that carries a checkout (checkout_now). The ask row is written first
    (under LOCK): a reply that then fails is withdrawn()."""
    now = time.time() if now is None else now
    if (path not in NOW_PATHS and path != 'auto') or checkout_now:
        return None
    if SURVEY_Q in str(text or '') or APP in str(frm or '') or is_stop(said):
        return None
    if len(str(text or '')) > TEXT_ROOM:
        return None
    name, conv = customer_key(frm), conversation(task)
    if not name and not conv:
        return None
    shout = _shoutout(root)
    if shout is None:
        return None                                     # opt_out unreadable: ask nothing
    survey = _tail_rows(os.path.join(str(root), LOG), SURVEY_TAIL)
    if opted_out(name, survey, shout, conv) or asked_today(name, conv, survey, shout, now):
        return None                                     # the cheap checks before the log reads below (review r1 M1)
    if path == 'auto':                                  # (1) first, then (4)
        path = ('after_checkout' if checkout_reply_before(root, task, ev_id, now)
                else 'sold_out' if sku and name else None)
        if path is None:
            return None
    if path == 'sold_out' and not name:
        return None
    with LOCK:
        survey = _tail_rows(os.path.join(str(root), LOG), SURVEY_TAIL)
        if opted_out(name, survey, shout, conv) or asked_today(name, conv, survey, shout, now):
            return None
        kind = '산' if path == 'after_checkout' and conv and _paid(root, conv) else '안 산'
        row = {'ts': int(now), 'status': 'asked', 'customer': name or '(익명)', 'conversation': None if name else conv,
               'kind': kind, 'sku': sku, 'item': None, 'channel': 'next_reply', 'path': path,
               'ref': '%s:%s:%d' % (path, name or conv, int(now))}
        try:
            with open(os.path.join(str(root), LOG), 'a', encoding='utf-8') as f:
                f.write(json.dumps(row, ensure_ascii=False) + '\n')
        except OSError:
            return None
    return '\n\n' + SURVEY_Q, row


def withdraw(root, row):
    """The reply with the survey did not go: the ask is withdrawn (survey_harness counts it neither as an ask nor as
    무응답). It still counts for the day's limit, on the safe side."""
    try:
        with open(os.path.join(str(root), LOG), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'ts': int(time.time()), 'status': 'withdrawn', 'ref': row.get('ref'),
                                'asked_ts': row.get('ts'), 'customer': row.get('customer'),
                                'conversation': row.get('conversation')}, ensure_ascii=False) + '\n')
    except OSError:
        pass
