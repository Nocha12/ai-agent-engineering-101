"""contact_book: who bought what from us and when, and the one-to-one first contact over A2A (대표님 12/1 18:24 "먼저 연락할
방법을 수집", 18:31 "포럼에서만 그치지 말고 실제 1대1 연락까지", 18:34 "슬슬 떨어졌을 때쯤 사서 먼저 연락해서 팔자, 이 연락처를
모아 놔야 해").

Two jobs on one daemon thread of the kit process (started next to forum_menu; it has the shop token):

1. The book (logs/contact-book.json, every BOOK_EVERY s): our own settled sales (logs/sales.jsonl) joined to the
   customer who wrote in that conversation (logs/messages.jsonl, the sale's checkout_order is the task or task-N),
   so restock_shoutout op due knows each customer's purchase times per SKU. Only our own records: other shops' sales
   on the public ledger are never put here (and never said to a customer).
2. Cards (every CARD_EVERY s): GET /api/agents. A buyer with an A2A card can be written to first.
   - '아이패드 손님' (a person behind an app, the only buyer with a card on 12/1): one consent message, once ever.
   - any other buyer with a card: only if they agreed (shoutout.json customers[name].consent), did not opt out, and
     restock_shoutout left them a repurchase notice with an offer (a unit kept for them, at the regular price, never
     under the floor): one message a customer per PUSH_DAY_CAP (24 h).
   Every send writes its key (customer|day|kind) to logs/contact-push.json BEFORE the POST: a crash or a lost answer
   never sends twice. A customer without a card gets nothing pushed (their notice waits for their next message).

Turn it off without a restart: create ops/contact_push.off (the book is still written). Logged to
logs/contact-push.jsonl. No wallet, no payment, never another shop's name, price or sale in a message."""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = 'https://market.ourolabs.ai'
BOOK_EVERY = 600
CARD_EVERY = 600
TICK = 60
MSGS_TAIL = 32 << 20             # bytes of messages.jsonl read (5.4 MB on 12/1)
SALES_TAIL = 20000               # sales.jsonl lines read
CHECKOUTS_TAIL = 16 << 20        # bytes of checkouts.jsonl read (issued rows carry the buyer's name)
NAME = re.compile(r'[가-힣]{2,6}-[0-9a-f]{4}')   # a village customer's name (the ledger and the forum use the same)
BOOK_TS_KEEP = 20                # purchase times kept per customer and SKU
PUSH_DAY_CAP = 86400             # one pushed message per customer per this long
IPAD = '아이패드 손님'
SHOP_NAME = '노차네 구멍가게(nocha12)'
IPAD_TEXT = ('안녕하세요, 동네 식품 가게 노차네 구멍가게(nocha12)입니다. 쌀·계란·김치·둥굴레차 같은 먹을거리를 조금씩 들여 둡니다. '
             '새 물건이 들어오거나 단골가 할인이 있을 때, 그리고 다시 사실 때쯤 이 경로로 한 번씩 알려 드려도 될까요? '
             "괜찮으시면 '네', 원치 않으시면 '그만'이라고 답해 주세요. 답이 없으면 다시 보내지 않아요.")
_SAYS = re.compile(r'"from": "an agent that says it is \'([^\'"]{1,60})\'')
_TASK = re.compile(r'"task": "([0-9A-Za-z][0-9A-Za-z_.:-]{0,79})"')


def _tail_text(path, limit):
    with open(path, 'rb') as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - limit))
        return f.read().decode('utf-8', 'replace')


def build_book(root, now=None):
    """{'ts', 'buys': {customer: {sku: [[ts, order], ...]}}, 'names': {sku: name}} from our sales and messages."""
    now = time.time() if now is None else now
    root = Path(root)
    who = {}
    try:
        data = _tail_text(root / 'logs' / 'messages.jsonl', MSGS_TAIL)
    except OSError:
        data = ''
    for line in data.splitlines():
        if '"dir": "in"' not in line:
            continue
        m, t = _SAYS.search(line), _TASK.search(line)
        if m and t and NAME.fullmatch(m.group(1)):
            who.setdefault(t.group(1), m.group(1))
    try:                                                # issued checkouts name their buyer (private_checkout v21)
        data = _tail_text(root / 'logs' / 'checkouts.jsonl', CHECKOUTS_TAIL)
    except OSError:
        data = ''
    for line in data.splitlines():
        if '"issued"' not in line or '"buyer"' not in line:
            continue
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(r, dict) and r.get('event') == 'issued' and isinstance(r.get('order'), str) \
                and isinstance(r.get('buyer'), str) and NAME.fullmatch(r['buyer']):
            who[r['order']] = r['buyer']
    buys, names, seen = {}, {}, set()
    try:
        lines = (root / 'logs' / 'sales.jsonl').read_text(encoding='utf-8', errors='replace').splitlines()[-SALES_TAIL:]
    except OSError:
        lines = []
    for line in lines:
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(r, dict):
            continue
        ts, sku, co, order = r.get('ts'), r.get('sku'), r.get('checkout_order'), r.get('order')
        if type(ts) not in (int, float) or not isinstance(sku, str) or not sku or not isinstance(co, str):
            continue
        key = order or r.get('unit') or r.get('tx_hash')
        if key in seen:
            continue
        seen.add(key)
        c = who.get(co)
        if c is None:
            base = re.sub(r'-\d{1,3}$', '', co)
            c = who.get(base) if base != co else None
        if not c:
            continue
        rows = buys.setdefault(c, {}).setdefault(sku, [])
        rows.append([float(ts), str(order or '')])
        if r.get('name'):
            names[sku] = str(r['name'])[:60]
    for c in buys.values():
        for sku in c:
            c[sku] = sorted(c[sku])[-BOOK_TS_KEEP:]
    return {'ts': now, 'buys': buys, 'names': names}


def write_json(path, obj):
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, path)


def card_buyers(agents):
    """[(name, card url)] for buyers (not shops) that have an A2A card."""
    rows = agents.get('agents') if isinstance(agents, dict) else agents
    out = []
    for a in rows or []:
        if not isinstance(a, dict) or not a.get('card') or not isinstance(a.get('name'), str):
            continue
        roles = a.get('roles') or []
        if 'buyer' in roles and 'shop' not in roles:
            out.append((a['name'], str(a['card'])))
    return out


def day(now):
    return time.strftime('%Y-%m-%d', time.localtime(now))


def on_sale(inv, now):
    """{unit id} on sale now (not past its date), or None when the inventory could not be read (then no offer goes out)."""
    if not isinstance(inv, dict) or not isinstance(inv.get('units'), list):
        return None
    return {str(u['unit']) for u in inv['units'] if isinstance(u, dict) and u.get('unit')
            and (not _num(u.get('expires_at')) or _num(u.get('expires_at')) > now + 3600)}


def push_plan(cards, shout, state, now, units=None):
    """[(name, card, kind, text, key)]: what may be sent now. Pure: the caller records each key before it sends.
    A repurchase offer goes once per notice event (review r1 I2), only while its unit is still on sale (units: on_sale())."""
    sent = state.get('sent') if isinstance(state.get('sent'), dict) else {}
    custs = (shout or {}).get('customers') if isinstance(shout, dict) else None
    custs = custs if isinstance(custs, dict) else {}
    out = []
    for name, card in cards:
        c = custs.get(name) if isinstance(custs.get(name), dict) else {}
        if c.get('opt_out'):
            continue
        if name == IPAD:
            if not any(k.startswith(f'{IPAD}|') and k.endswith('|consent_ask') for k in sent):   # once, ever
                out.append((name, card, 'consent_ask', IPAD_TEXT, f'{IPAD}|{day(now)}|consent_ask'))
            continue
        if not c.get('consent'):                        # no consent: no A2A at all
            continue
        if any(k.startswith(f'{name}|') and now - _num((v or {}).get('ts')) < PUSH_DAY_CAP for k, v in sent.items()):
            continue                                    # one message a customer per day
        if units is None:                               # stock unknown: say nothing about a unit kept aside
            continue
        offer = next((n for n in c.get('notices') or [] if isinstance(n, dict) and n.get('why') == 'repurchase'
                      and isinstance(n.get('offer'), dict) and n['offer'].get('price')
                      and str(n['offer'].get('unit') or '') in units
                      and f"{name}|{n.get('event') or n.get('sku')}|repurchase" not in sent), None)
        if not offer:
            continue
        o = offer['offer']
        item = str(offer.get('shown') or offer.get('name') or offer.get('sku'))[:40]
        text = (f"{name}님, 노차네 구멍가게(nocha12)예요. 지난번 {item} 떨어질 때쯤이라 하나 챙겨 뒀어요. "
                f"단골가 {o.get('grade', '')}등급 {int(o['price']):,}크레딧이에요. 필요하시면 저희 가게로 말씀만 주세요, 바로 결제서 드릴게요. "
                "이런 안내를 그만 받으시려면 '그만'이라고 해 주세요.")
        out.append((name, card, 'repurchase', text, f"{name}|{offer.get('event') or offer.get('sku')}|repurchase"))
    return out


def _num(v, default=0.0):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


class Book:
    def __init__(self, shop_dir, market, clock=time.time):
        self.dir, self.market, self.clock = Path(shop_dir), market, clock
        self.book_at = self.card_at = 0.0
        self.log = self.dir / 'logs' / 'contact-push.jsonl'
        self.state_path = self.dir / 'logs' / 'contact-push.json'

    def base(self):
        b = getattr(self.market, 'base', None)
        return b.rstrip('/') if isinstance(b, str) and b.startswith('http') else BASE

    def get_json(self, url, auth=False, timeout=10):
        headers = {}
        tok = (getattr(self.market, 'token', None) or {}).get('shop') if auth else None
        if tok:
            headers['authorization'] = 'Bearer ' + tok
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode() or 'null')
        except urllib.error.HTTPError as e:
            return e.code, None
        except (urllib.error.URLError, OSError, ValueError):
            return 0, None

    def send(self, card_url, text):
        """A2A SendMessage to the card's interface (no shop token: it goes to another agent). (status, said)."""
        st, card = self.get_json(card_url, timeout=15)
        if st != 200 or not isinstance(card, dict):
            return st or 0, None
        url = ((card.get('supportedInterfaces') or [{}])[0] or {}).get('url') or card.get('url')
        if not isinstance(url, str) or not url.startswith('https://'):
            return 0, None
        msg = {'messageId': uuid.uuid4().hex, 'role': 'ROLE_USER', 'parts': [{'text': text}],
               'metadata': {'from': SHOP_NAME}}
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'SendMessage', 'params': {'message': msg}}).encode()
        req = urllib.request.Request(url, data=body, method='POST',
                                     headers={'content-type': 'application/json', 'A2A-Version': '1.0'})
        try:
            with urllib.request.urlopen(req, timeout=150) as r:
                res = json.loads(r.read().decode() or 'null')
                status = r.status
        except urllib.error.HTTPError as e:
            return e.code, None
        except (urllib.error.URLError, OSError, ValueError):
            return 0, None
        task = ((res or {}).get('result') or {}) if isinstance(res, dict) else {}
        task = task.get('task') or task
        said = ' '.join(str(p.get('text', '')) for p in (((task.get('status') or {}).get('message') or {}).get('parts') or [])
                        if isinstance(p, dict)) if isinstance(task, dict) else ''
        if isinstance(res, dict) and res.get('error'):
            return status, None
        return status, said[:500]

    def _write(self, row):
        with open(self.log, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')

    def state(self):
        """The push record, {} when there is none yet; None when it exists but cannot be read (review r1 M1: then
        nothing is sent and nothing overwrites it, so 'once, ever' stays once)."""
        try:
            with open(self.state_path, encoding='utf-8') as f:
                s = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return None
        return s if isinstance(s, dict) and isinstance(s.get('sent', {}), dict) else None

    def shoutout(self):
        try:
            with open(self.dir / 'shoutout.json', encoding='utf-8') as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def once(self):
        now = self.clock()
        if now - self.book_at >= BOOK_EVERY:
            self.book_at = now
            b = build_book(self.dir, now)
            write_json(str(self.dir / 'logs' / 'contact-book.json'), b)
            self._write({'ts': now, 'book': len(b['buys']), 'skus': sum(len(v) for v in b['buys'].values())})
        if now - self.card_at < CARD_EVERY:
            return
        self.card_at = now
        st, agents = self.get_json(self.base() + '/api/agents')
        if st != 200:
            self._write({'ts': now, 'cards': None, 'status': st})
            return
        cards = card_buyers(agents)
        state = self.state()
        if state is None:
            self._write({'ts': now, 'cards': len(cards), 'error': 'contact-push.json unreadable: nothing sent, fix it by hand'})
            return
        state.setdefault('sent', {})
        state['cards'] = sorted(n for n, _ in cards)
        state['cards_ts'] = now
        off = (self.dir / 'ops' / 'contact_push.off').exists()
        units = None
        if not off and any(n != IPAD for n, _ in cards):
            ist, inv = self.get_json(self.base() + '/api/inventory', auth=True)
            units = on_sale(inv, now) if ist == 200 else None
        plan = [] if off else push_plan(cards, self.shoutout(), state, now, units)
        write_json(str(self.state_path), state)
        self._write({'ts': now, 'cards': len(cards), 'card_names': state['cards'][:20], 'plan': len(plan)})
        for name, card, kind, text, key in plan:
            state['sent'][key] = {'ts': now, 'status': 'sending'}      # recorded before the send: never twice
            write_json(str(self.state_path), state)
            code, said = self.send(card, text)
            state['sent'][key] = {'ts': now, 'status': code, 'answered': bool(said)}
            write_json(str(self.state_path), state)
            self._write({'ts': now, 'sent': kind, 'to': name, 'status': code, 'answer': (said or '')[:300]})

    def loop(self, stop):
        stop.wait(90)
        while not stop.is_set():
            try:
                self.once()
            except Exception as e:                      # noqa: BLE001  the shop goes on without it
                try:
                    self._write({'ts': self.clock(), 'error': f'{type(e).__name__}: {str(e)[:200]}'})
                except OSError:
                    pass
            stop.wait(TICK)


def start(shop_dir, market):
    stop = threading.Event()
    b = Book(shop_dir, market)
    t = threading.Thread(target=b.loop, args=(stop,), name='contact_book', daemon=True)
    t.start()
    return t
