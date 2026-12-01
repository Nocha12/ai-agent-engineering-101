"""ops/tool_router.py and its hook in agent_kit_records (owner 12/01 #14808): a hint, never a gate."""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tool_router as R                                     # noqa: E402


class Resp:
    def __init__(self, code, body):
        self.status_code, self.body = code, body

    def json(self):
        return self.body


def jev(choice, conf=0.95, code=200, calls=None):
    def post(url, json=None, headers=None, timeout=None):
        if calls is not None:
            calls.append({'url': url, 'body': json, 'auth': (headers or {}).get('Authorization'), 'timeout': timeout})
        if isinstance(choice, Exception):
            raise choice
        return Resp(code, {'answers': {'intent': {'choice': choice, 'confidence': conf}}})
    return post


class Ev:
    def __init__(self, i, text, kind='human', history=None, task=None):
        self.id, self.text, self.kind, self.history, self.task = i, text, kind, history or [], task
        self.done = threading.Event()

    def view(self):
        return {'id': self.id, 'text': self.text}


class Unit(unittest.TestCase):
    def test_classify_reads_the_answer_and_sends_the_intents(self):
        calls = []
        self.assertEqual(R.classify('국간장 있어요?', [{'role': 'customer', 'text': 'x'}], post=jev('soldout', 0.8, calls=calls),
                                    key='k')[:2], ('soldout', 0.8))
        b = calls[0]['body']
        self.assertEqual(b['model'], 'typesafe/jev-1.14')
        self.assertEqual(set(b['questions']['intent']['criteria']), set(R.INTENTS))
        self.assertIn('earlier_in_this_conversation', b['state'])
        self.assertEqual(calls[0]['auth'], 'Bearer k')
        t = calls[0]['timeout']
        self.assertLessEqual(t.read, 5)
        self.assertLessEqual(t.connect, 2)

    def test_classify_fails_quiet(self):
        for post in (jev(RuntimeError('down')), jev('soldout', code=500), jev('nonsense'), jev('order', conf=float('nan')),
                     jev('order', conf=True)):
            self.assertEqual(R.classify('x', post=post, key='k')[:2], (None, None))
        saved = {k: os.environ.pop(k, None) for k in ('AGENT_LLM_KEY', 'OPENROUTER_API_KEY')}
        try:
            calls = []
            self.assertEqual(R.classify('x', post=jev('order', calls=calls))[:2], (None, None))   # no key: no call
            self.assertEqual(calls, [])
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_hint_lines(self):
        self.assertIn('대체품', R.hint('soldout', 0.9, '국간장 있어요?'))
        self.assertIn('restock_shoutout {op: want}', R.hint('soldout', 0.9, '국간장 있어요?'))
        self.assertIn('never 원', R.hint('haggle', 0.9, '1,500에 안 될까요?'))
        self.assertIn('earlier_in_this_conversation', R.hint('order', 0.9, '그럼 그거 2개 주세요.'))
        self.assertIn('restock_shoutout {op: declined', R.hint('refusal', 0.9, '안 살래요'))
        self.assertEqual(R.hint('soldout', 0.3, '국간장'), '')                       # low confidence: nothing
        self.assertEqual(R.hint(None, None, '국간장'), '')
        self.assertIn('another language', R.hint(None, None, 'Hi, do you have milk?'))
        self.assertTrue(R.hint('stock', 0.9, 'Hi, do you have milk?').startswith('Tool route hint (advice only'))
        self.assertNotIn('another language', R.hint('stock', 0.9, '우유 있어요? milk'))

    def test_route_once_per_message_and_off_file(self):
        with tempfile.TemporaryDirectory() as d:
            seen, rows, calls = set(), [], []
            evs = [Ev('m1', '국간장 있어요?'), Ev('m2', '안녕', kind='timer'), Ev('m3', 'Hi milk?', kind='a2a')]
            out = R.route(evs, seen, write=rows.append, root=d, post=jev('soldout', calls=calls), key='k')
            self.assertIn('[m1]', out)
            self.assertIn('[m3]', out)
            self.assertNotIn('m2', out)                                               # not a customer message
            self.assertEqual(len(calls), 2)
            self.assertEqual([r['id'] for r in rows], ['m1', 'm3'])
            self.assertNotIn('text', rows[0])                                         # no customer text in the log
            self.assertEqual(R.route(evs, seen, root=d, post=jev('soldout', calls=calls), key='k'), '')
            self.assertEqual(len(calls), 2)                                           # once a message
            os.makedirs(os.path.join(d, 'ops'))
            Path(d, R.OFF).write_text('')
            self.assertEqual(R.route([Ev('m9', '두부 있어요?')], set(), root=d, post=jev('soldout', calls=calls), key='k'), '')
            self.assertEqual(len(calls), 2)                                           # off: no call at all

    def test_off_file_is_in_this_round_dir_whatever_the_cwd(self):   # review r1 I1: the kit runs from the repo root
        self.assertEqual(R.ROUND, str(Path(__file__).resolve().parent.parent))
        saved, cwd = R.ROUND, os.getcwd()
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as elsewhere:
            try:
                R.ROUND = d
                os.chdir(elsewhere)
                calls = []
                self.assertIn('[m1]', R.route([Ev('m1', '두부?')], set(), post=jev('stock', calls=calls), key='k'))
                os.makedirs(os.path.join(d, 'ops'))
                Path(d, R.OFF).write_text('')
                self.assertEqual(R.route([Ev('m2', '두부?')], set(), post=jev('stock', calls=calls), key='k'), '')
                self.assertEqual(len(calls), 1)
            finally:
                R.ROUND = saved
                os.chdir(cwd)

    # 12/01 replay: four conditional orders Jev put under order (0.63-0.82); the stock check comes first
    SAMPLES = {
        'm89c3e4': '차는 샀습니다. 아까 말씀드린 혼자 먹을 면 재고도 이어서 확인해 주세요. 소량으로 먹을 만한 게 있으면 가격과 등급, 남은 기한을 알려주시고, 괜찮으면 결제서 부탁합니다.',
        'm6d01ee': '아까 문의드린 일반 치약·칫솔이랑 작업복용 세탁세제, 실제 재고 있으면 상품명·구성·가격·등급이랑 결제서 부탁합니다. 없는 건 괜찮습니다.',
        'me938f6': '혼자 쓰는 올리브유를 찾고 있어요. 실제 재고 중 250~500ml 단품이 있나요? 상품명·용량·등급·소비기한·가격을 알려주세요. 묶음 말고 조건 맞는 단품이 있으면 결제서 부탁드려요.',
        'm8fda11': '안녕하세요. 남편이랑 나눠 먹을 단팥빵 찾는데요. 오늘 실제로 있는 상품이 있으면 상품명, 등급, 가격, 소비기한이랑 재고 확인 부탁드려요. 조건 확인되면 결제서도 주세요. 없으면 안 사겠습니다.',
    }

    @staticmethod
    def first_step(h):
        body = h.split(': ', 1)[1] if ': ' in h else h
        return body.split(' ', 1)[0]

    def test_order_hint_checks_stock_first(self):
        for (i, text), conf in zip(self.SAMPLES.items(), (0.82, 0.75, 0.78, 0.63)):
            h = R.hint('order', conf, text)
            self.assertEqual(self.first_step(h.split('Tool route hint (advice only, you decide): ', 1)[1]),
                             'check_item_inventory', (i, h))
            self.assertIn('Stock first:', h, i)
            self.assertLess(h.index('check_item_inventory'), h.index('private_checkout'), i)
            self.assertIn('only for a unit that check confirmed', h, i)
        plain = R.hint('order', 0.9, '그럼 그거 2개 주세요.')         # a plain follow-up order: no conditional line
        self.assertNotIn('Stock first:', plain)
        self.assertIn('earlier_in_this_conversation', plain)
        self.assertTrue(plain.split(': ', 1)[1].split('order: ', 1)[1].startswith('check_item_inventory'))
        for k in ('stock', 'soldout', 'haggle', 'refusal', 'payment'):    # other intents: no stock-first line
            self.assertNotIn('Stock first:', R.hint(k, 0.9, self.SAMPLES['m6d01ee']))

    def test_substitute_line_says_no_checkout_yet(self):          # review r1 M2
        for k in ('stock', 'order', 'soldout'):
            self.assertIn('no checkout for the substitute in this reply', R.INTENTS[k][1])

    def test_route_limit_marks_the_rest_seen(self):
        seen, calls = set(), []
        evs = [Ev(f'm{i}', '두부 있어요?') for i in range(5)]
        R.route(evs, seen, root=tempfile.gettempdir(), post=jev('stock', calls=calls), key='k', limit=2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(seen, {f'm{i}' for i in range(5)})


class Hook(unittest.TestCase):
    """agent_kit_records adds the hint to the model's last message; a broken router changes nothing else."""

    def run_kit(self, post, off=False):
        import test_agent_kit_records as T
        import agent_kit_records as rec
        ak = T.fake_kit()
        got = []

        class Model:
            def complete(self, messages, max_tokens=4000):
                got.append(messages[-1]['content'])
                return 'raw'

        def fresh(self):
            out, self.inbox = self.inbox, []
            return out

        def run_once(self, events):
            self.model.complete([{'role': 'user', 'content': 'context'}])
            self.model.complete([{'role': 'user', 'content': 'context'}, {'role': 'user', 'content': 'Observation: ok'}])

        ak.Mind.fresh, ak.Mind.run_once, ak.Model = fresh, run_once, Model
        saved, round_ = R.classify, R.ROUND
        R.classify = lambda text, history=None, post=None, key=None, timeout=None: saved(text, history, post=post_, key='k')
        post_ = post
        cwd = os.getcwd()
        try:
            with tempfile.TemporaryDirectory() as d:
                os.chdir(d)
                R.ROUND = d
                if off:
                    os.makedirs('ops')
                    Path(R.OFF).write_text('')
                logs = Path(d) / 'logs'
                rec.install(ak, logs)
                m = ak.Mind()
                m.model, m.inbox = Model(), []
                ak.Mind.run_once(m, [Ev('mA', '그럼 그거 2개 주세요.', history=[{'text': '두부과자 있어요?'}])])
                log = (logs / 'tool-router.jsonl').read_text(encoding='utf-8') if (logs / 'tool-router.jsonl').exists() else ''
        finally:
            os.chdir(cwd)
            R.classify = saved
            R.ROUND = round_
        return got, log

    def test_hint_added_once(self):
        got, log = self.run_kit(jev('order'))
        self.assertIn('Tool route hint', got[0])
        self.assertIn('[mA] Tool route hint', got[0])
        self.assertNotIn('Tool route hint', got[1])                                  # the same message: once
        row = json.loads(log.splitlines()[0])
        self.assertEqual((row['id'], row['intent'], row['hinted']), ('mA', 'order', True))

    def test_broken_or_off_router_leaves_the_prompt(self):
        got, _ = self.run_kit(jev(RuntimeError('down')))           # the kit's own re-add of the message stays as before
        self.assertFalse(any('Tool route hint' in g for g in got), got)
        self.assertEqual(len(got), 2)
        self.assertTrue(got[0].startswith('context') and got[1] == 'Observation: ok', got)
        got, log = self.run_kit(jev('order'), off=True)
        self.assertFalse(any('Tool route hint' in g for g in got), got)
        self.assertEqual(log, '')


if __name__ == '__main__':
    unittest.main()
