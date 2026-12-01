import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import survey_harness as h

T0 = 1796130000


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, 'logs'))

    def put(self, *rs):
        with open(os.path.join(self.d, h.LOG), 'a', encoding='utf-8') as f:
            for r in rs:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

    def read(self):
        return [json.loads(l) for l in open(os.path.join(self.d, h.LOG), encoding='utf-8')]

    def test_unanswered_ask_becomes_no_answer_once(self):
        self.put({'ts': T0, 'status': 'asked', 'customer': '김씨', 'kind': '산', 'sku': 'MILK'},
                 {'ts': T0, 'status': 'asked', 'customer': '이씨', 'kind': '안 산', 'sku': 'EGG'},
                 {'ts': T0 + 60, 'status': 'answered', 'customer': '이씨', 'kind': '안 산', 'good': '친절해요', 'bad': '가격이 비싸요', 'answer': '...'})
        h.run(self.d, T0 + 3600)
        self.assertFalse([r for r in self.read() if r['status'] == '무응답'])       # not yet 2 h
        h.run(self.d, T0 + 3 * 3600)
        h.run(self.d, T0 + 4 * 3600)
        silent = [r for r in self.read() if r['status'] == '무응답']
        self.assertEqual([(r['customer'], r['asked_ts']) for r in silent], [('김씨', T0)])

    def test_report_counts_topics_useful_and_candidates(self):
        rs = []
        for i in range(12):
            rs.append({'ts': T0 + i, 'status': 'asked', 'customer': f'c{i}', 'kind': '산'})
            rs.append({'ts': T0 + i + 1, 'status': 'answered', 'customer': f'c{i}', 'kind': '산', 'item': '우유',
                       'good': '답이 빨라요', 'bad': '가격이 비싸요' if i % 2 else '품절이 잦아요', 'answer': 'x'})
        rs.append({'ts': T0 + 50, 'status': 'answered', 'customer': 'z', 'kind': '안 산', 'good': '없어요', 'bad': None, 'answer': '없어요'})
        self.put(*rs)
        r = h.run(self.d, T0 + 100)
        text = open(r['report'], encoding='utf-8').read()
        self.assertIn('응답률', text)
        self.assertIn('쓸모 있는 답 12/13', text)
        self.assertIn('| 가격 | 0 | 6 |', text)
        self.assertIn('| 응답 속도 | 12 | 0 |', text)
        self.assertIn('1. **가격**', text)
        self.assertIn('2. **재고**', text)
        self.assertIsNone(h.run(self.d, T0 + 200)['report'])                     # same day, < 10 new answers

    def test_a2a_answers_not_counted_as_complaints(self):          # review M2
        self.put({'ts': T0, 'status': 'asked', 'customer': 'p', 'kind': '지난', 'channel': 'a2a'},
                 {'ts': T0 + 5, 'status': 'answered', 'customer': 'p', 'kind': '지난', 'channel': 'a2a',
                  'good': None, 'bad': None, 'answer': '가격이 싸서 좋아요'})
        text = open(h.run(self.d, T0 + 100)['report'], encoding='utf-8').read()
        self.assertIn('| 가격 | 0 | 0 |', text)
        self.assertIn('나뉘지 않은 A2A 답 1건', text)

    def test_empty_log_writes_nothing(self):
        self.assertIsNone(h.run(self.d, T0)['report'])


if __name__ == '__main__':
    unittest.main()
