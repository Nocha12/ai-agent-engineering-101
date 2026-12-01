"""12/02 06:10 check (W-20261124-1650-AXRound4준비 owner-1202-0610), from the day's real samples:
1) wait_note: a customer message of this run waiting WAIT_NOTE_AT s or more is named to the model (453599c4 03:57 nine
   vegetable lookups, reply at +99 s; 462b97ce 05:12 six lookups, reply at +107 s: both got the busy answer at 80 s).
2) sent_grade_line: the food checkout's signed 'C등급(가게 서명)' line (66098bb1 허주연 03:41) is logged, not ''.
3) food_reply_note no longer says the grade is on the first line (the first line is the checkout token).
4) survey_harness: 장준호-b547 06:02 answer mb6f49d, left unrecorded by the model, becomes the answer row.
Run: python -I ops/test_wait_grade_survey_1202.py"""
import json
import os
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agent_kit_records as rec  # noqa: E402
import survey_harness as h  # noqa: E402


class Ev:
    def __init__(self, id, at, kind='a2a', done=False):
        self.id, self.kind, self.at, self.done = id, kind, at, threading.Event()
        if done:
            self.done.set()


T = 1796150000.0


class WaitNote(unittest.TestCase):
    def test_453599c4_named_after_45s(self):
        evs = [Ev('m827ce6', T)]
        self.assertEqual(rec.wait_note(evs, T + 30, 80), '')                # early: nothing added
        note = rec.wait_note(evs, T + 52, 80)
        self.assertIn('m827ce6 has waited 52 s', note)
        self.assertIn('no more lookups first', note)
        self.assertIn('busy answer', note)
        self.assertEqual(rec.wait_note(evs, T + 85, 80), '')                # gone already: no use

    def test_answered_or_not_a2a_or_none(self):
        self.assertEqual(rec.wait_note([Ev('a', T, done=True), Ev('b', T, kind='market')], T + 60, 80), '')
        self.assertEqual(rec.wait_note(None, T, 80), '')
        self.assertEqual(rec.wait_note([object()], T, 80), '')              # odd event: ignored, no error

    def test_several_messages_each_once(self):
        a, b = Ev('ma655df', T), Ev('m62a650', T + 10)
        note = rec.wait_note([a, b, a], T + 60, 80)
        self.assertEqual(note.count('ma655df'), 1)
        self.assertIn('m62a650 has waited 50 s', note)


class C:
    def __init__(self, note):
        self.note = note


class GradeLine(unittest.TestCase):
    BODY = ('checkout_jwt: eyJ...\n구매 방법: ...\n두부(국산 500g) · C등급(가게 서명) · 재고 ID u-19b33ee994aa · 3,929 크레딧 · '
            '소비기한 12/02 13:35 KST\n...')

    def test_food_signed_line_is_logged(self):
        self.assertEqual(rec.sent_grade_line(C('등급 근거: ...'), self.BODY), 'C등급(가게 서명)')
        self.assertEqual(rec.sent_grade_line(C(None), self.BODY), 'C등급(가게 서명)')

    def test_graded_note_kept_and_none_when_absent(self):
        self.assertEqual(rec.sent_grade_line(C('등급 근거: 시장 B'), 'x 등급 근거: 시장 B y'), '등급 근거: 시장 B')
        self.assertEqual(rec.sent_grade_line(C('등급 근거'), 'no grade here'), '')


class FoodNote(unittest.TestCase):
    def test_not_first_line(self):
        note = rec.food_reply_note('C', {'x': 1}, '12/02 13:35 KST')
        self.assertNotIn('맨 앞 줄', note)
        self.assertIn('첫 줄은 결제 토큰', note)
        self.assertIn("'C등급(가게 서명)'", note)


ASK = {"ts": 1796158933, "status": "asked", "customer": "장준호-b547", "conversation": None, "kind": "안 산",
       "sku": "G146f9a0d", "item": None, "channel": "next_reply", "path": "first_no",
       "ref": "first_no:장준호-b547:1796158933", "lost_deal": "first_no"}
IN = {"dir": "in", "id": "mb6f49d", "kind": "a2a",
      "from": "an agent that says it is '장준호-b547' (unverified: anyone can claim a name), over A2A",
      "text": "좋은 점은 반찬용 두부와 다른 상품이라고 분명히 구분해 말씀해 주신 거예요. 아쉬운 점은 오늘 찾던 두부나 채소가 없다는 거네요. "
              "조건 맞는 재고가 생기면 알려주세요.", "data": None, "task": "29d7b6fb-9cc7-4fea-aad9-d530dd96e929",
      "ts": 1796158938.005}
OUT = {"dir": "out", "id": "mb6f49d", "kind": "a2a", "task": IN['task'], "text": "네, 고마워요.", "ts": 1796158952.42}


class SurveyFromMessages(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, 'logs'))

    def put(self, name, *rs):
        with open(os.path.join(self.d, name), 'a', encoding='utf-8') as f:
            for r in rs:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

    def read(self):
        with open(os.path.join(self.d, h.LOG), encoding='utf-8') as f:
            return [json.loads(x) for x in f]

    def test_jang_answer_recorded_then_no_silence(self):
        other = dict(IN, id='mzz', **{'from': "an agent that says it is '박씨-1' over A2A"})
        self.put(h.LOG, ASK)
        self.put(h.MESSAGES, other, IN, OUT)
        h.run(self.d, ASK['ts'] + 60)                                      # model's turn first: nothing yet
        self.assertEqual([r['status'] for r in self.read()], ['asked'])
        h.run(self.d, ASK['ts'] + 6 * 60)
        ans = [r for r in self.read() if r['status'] == 'answered']
        self.assertEqual(len(ans), 1)
        self.assertEqual((ans[0]['customer'], ans[0]['from_message'], ans[0]['asked_ts']), ('장준호-b547', 'mb6f49d', ASK['ts']))
        self.assertIn('아쉬운 점은', ans[0]['answer'])
        h.run(self.d, ASK['ts'] + 3 * 3600)
        self.assertFalse([r for r in self.read() if r['status'] == '무응답'])
        self.assertEqual(len([r for r in self.read() if r['status'] == 'answered']), 1)   # once

    def test_model_recorded_or_no_cue_or_late_is_left(self):
        self.put(h.LOG, ASK, {'ts': ASK['ts'] + 20, 'status': 'answered', 'customer': '장준호-b547', 'answer': '...'})
        self.put(h.MESSAGES, IN)
        h.run(self.d, ASK['ts'] + 600)
        self.assertEqual(len([r for r in self.read() if r['status'] == 'answered']), 1)
        d2 = tempfile.mkdtemp()
        os.makedirs(os.path.join(d2, 'logs'))
        self.d = d2
        self.put(h.LOG, ASK)
        self.put(h.MESSAGES, dict(IN, text='두부 있어요? 010-1234-5678'), dict(IN, id='late', ts=ASK['ts'] + 20 * 60))
        h.run(self.d, ASK['ts'] + 3 * 3600)
        self.assertEqual([r['status'] for r in self.read()], ['asked', '무응답'])

    def test_contact_hidden(self):
        self.put(h.LOG, ASK)
        self.put(h.MESSAGES, dict(IN, text='아쉬운 점은 없어요. 연락은 010-1234-5678 이나 a.b@c.com'))
        h.run(self.d, ASK['ts'] + 600)
        a = [r for r in self.read() if r['status'] == 'answered'][0]['answer']
        self.assertNotIn('010-1234', a)
        self.assertNotIn('a.b@c.com', a)


if __name__ == '__main__':
    unittest.main()
