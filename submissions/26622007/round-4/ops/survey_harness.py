"""Survey meta-harness (대표님 12/01 #14815).

Run from checkout_watch (every few minutes). It
1) writes a '무응답' row for every survey ask that got no answer within NO_ANSWER_AFTER, and
2) once a day, or after every BATCH new answers, writes logs/survey-harness/<date>.md: answers by topic
   (가격·재고·응답 속도·결제·품목 구성), the share of useful answers, and the 1-3 strongest improvement
   candidates with samples and numbers. The 3-hour shop review reads that file; a candidate becomes a
   change only through test -> review -> lock -> observe.
Nothing here changes how the shop sells; it only reads and writes logs/.
"""
import json
import os
import re
import sys
import time

NO_ANSWER_AFTER = 2 * 3600
BATCH = 10
LOG = 'logs/survey.jsonl'
OUT = 'logs/survey-harness'
STATE = 'logs/survey-harness/state.json'
TOPICS = {
    '가격': ('가격', '비싸', '비싼', '싸', '저렴', '크레딧', '할인', '값', '원가', '흥정'),
    '재고': ('재고', '품절', '없어', '없었', '떨어', '입고', '수량', '남은'),
    '응답 속도': ('빠르', '빨라', '느리', '느려', '늦', '기다', '응답', '답장', '답이', '바로'),
    '결제': ('결제', '정산', '결제서', '서명', '환불', '송금'),
    '품목 구성': ('품목', '종류', '다양', '물건', '상품', '구색', '식품', '비식품', '기한', '등급', '신선'),
}
EMPTY = re.compile(r'^\s*(없어요|없음|없다|몰라요|모름|글쎄|딱히|그냥|ㅇㅇ|네|아니요?|좋아요|괜찮아요)[\s.!~]*$')


def rows(root):
    p = os.path.join(root, LOG)
    out = []
    try:
        with open(p, encoding='utf-8', errors='replace') as f:
            for line in f:
                if line.startswith('{'):
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def who(r):
    return r.get('customer') if r.get('customer') not in (None, '(익명)') else ('conv:' + str(r.get('conversation')))


def no_answers(rs, now):
    """'무응답' rows to add: asks older than NO_ANSWER_AFTER with no answer and no 무응답 row yet."""
    out = []
    for i, a in enumerate(rs):
        if a.get('status') != 'asked' or now - (a.get('ts') or 0) < NO_ANSWER_AFTER:
            continue
        k, t = who(a), a.get('ts') or 0
        if any(who(b) == k and (b.get('ts') or 0) >= t and b.get('status') in ('answered', '무응답', 'opt_out')
               and (b.get('status') in ('answered', 'opt_out') or b.get('asked_ts') == t) for b in rs):
            continue                                # an answer, its 무응답 row, or a stop (review M3) ends the ask
        out.append({'ts': int(now), 'status': '무응답', 'asked_ts': t, 'customer': a.get('customer'),
                    'conversation': a.get('conversation'), 'kind': a.get('kind'), 'sku': a.get('sku'),
                    'item': a.get('item'), 'good': None, 'bad': None, 'answer': None, 'by': 'survey_harness'})
    return out


def topics(text):
    t = text or ''
    return [k for k, words in TOPICS.items() if any(w in t for w in words)]


def useful(r):
    parts = [x for x in (r.get('good'), r.get('bad'), r.get('answer')) if x]
    return any(len(x.strip()) >= 4 and not EMPTY.match(x) for x in parts) and bool(topics(' '.join(parts)) or r.get('bad'))


def report(rs, now):
    asks = [r for r in rs if r.get('status') == 'asked']
    ans = [r for r in rs if r.get('status') == 'answered']
    silent = [r for r in rs if r.get('status') == '무응답']
    use = [r for r in ans if useful(r)]
    good, bad = {k: [] for k in TOPICS}, {k: [] for k in TOPICS}
    unsplit = []
    for r in ans:
        if r.get('channel') == 'a2a' and not r.get('good') and not r.get('bad'):
            unsplit.append(r)                       # an A2A reply as it came: not split into good / bad (review M2)
            continue
        for k in topics(r.get('good') or ''):
            good[k].append(r)
        for k in topics(r.get('bad') or (r.get('answer') if not r.get('good') else '') or ''):
            bad[k].append(r)
    by_kind = {k: (sum(1 for r in asks if r.get('kind') == k), sum(1 for r in ans if r.get('kind') == k)) for k in ('산', '안 산', '지난')}
    day = time.strftime('%Y-%m-%d', time.localtime(now))
    L = [f'# 앙케이트 메타 하네스 {day} ({time.strftime("%H:%M", time.localtime(now))})', '',
         f'- 물음 {len(asks)} · 답 {len(ans)} · 무응답 {len(silent)} · 응답률 {len(ans) / len(asks):.0%}' if asks else '- 물음 0',
         f'- 쓸모 있는 답 {len(use)}/{len(ans)}' + (f' ({len(use) / len(ans):.0%})' if ans else ''),
         '- 손님 종류별 물음/답: ' + ', '.join(f'{k} {a}/{b}' for k, (a, b) in by_kind.items()),
         f'- 좋은/아쉬운 점으로 나뉘지 않은 A2A 답 {len(unsplit)}건(주제 표에서 뺌, 원문은 logs/survey.jsonl)', '',
         '| 주제 | 좋은 점 | 아쉬운 점 |', '|---|---|---|']
    L += [f'| {k} | {len(good[k])} | {len(bad[k])} |' for k in TOPICS]
    cands = sorted((k for k in TOPICS if bad[k]), key=lambda k: (-len(bad[k]), k))[:3]
    L += ['', '## 개선 후보 (상위 1~3)', '']
    if not cands:
        L.append('- 아직 없음: 아쉬운 점이 주제로 묶인 답이 없다.')
    for n, k in enumerate(cands, 1):
        L.append(f'{n}. **{k}**: 아쉬운 점 {len(bad[k])}건 (좋은 점 {len(good[k])}건)')
        for r in bad[k][-3:]:
            L.append(f'   - [{r.get("kind")}] {r.get("item") or "-"}: "{(r.get("bad") or r.get("answer") or "")[:120]}"')
    L += ['', '후보는 바로 고치지 않는다: 시험 → 독립 리뷰 → 잠금 안 반영 → 30분 관찰 (대표님 12/01 #14815).', '']
    return day, '\n'.join(L), len(ans)


def without_withdrawn(rs):
    """An ask whose reply never went (ops/survey_trigger.py withdraw) is neither an ask nor a 무응답."""
    gone = {(r.get('ref'), r.get('asked_ts')) for r in rs if r.get('status') == 'withdrawn'}
    # 12/02 survey3: an ask corrected as never sent (reason not_sent) loses the 무응답 row written before the correction
    void = {(r.get('customer'), r.get('asked_ts')) for r in rs
            if r.get('status') == 'withdrawn' and r.get('reason') == 'not_sent'}
    return [r for r in rs if r.get('status') != 'withdrawn'
            and not (r.get('status') == 'asked' and (r.get('ref'), r.get('ts')) in gone)
            and not (r.get('status') == '무응답' and (r.get('customer'), r.get('asked_ts')) in void)]


def run(root='.', now=None):
    now = time.time() if now is None else now
    rs = without_withdrawn(rows(root))
    add = no_answers(rs, now)
    if add:
        with open(os.path.join(root, LOG), 'a', encoding='utf-8') as f:
            for r in add:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        rs += add
    os.makedirs(os.path.join(root, OUT), exist_ok=True)
    try:
        with open(os.path.join(root, STATE), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    day, text, n = report(rs, now)
    if not rs or (st.get('day') == day and n - st.get('answers', 0) < BATCH):
        return {'no_answer_added': len(add), 'report': None}
    p = os.path.join(root, OUT, day + '.md')
    with open(p + '.tmp', 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(p + '.tmp', p)
    with open(os.path.join(root, STATE) + '.tmp', 'w', encoding='utf-8') as f:
        json.dump({'day': day, 'answers': n, 'ts': int(now)}, f)
    os.replace(os.path.join(root, STATE) + '.tmp', os.path.join(root, STATE))
    return {'no_answer_added': len(add), 'report': p}


if __name__ == '__main__':
    print(json.dumps(run(sys.argv[1] if len(sys.argv) > 1 else '.'), ensure_ascii=False))
