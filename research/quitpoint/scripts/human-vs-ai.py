"""AI 试玩打分和真人差多少：读 jh13c/ai-game-playtests 的公开打分表（6 名真人、每版 5 次 AI，4 款游戏 × 2 个版本）。
那个仓库没写许可证，所以数据不放进本项目，自己克隆一份再跑：
  git clone https://github.com/jh13c/ai-game-playtests /tmp/agp && python3 scripts/human-vs-ai.py /tmp/agp/data
"""
import collections
import csv
import statistics as st
import sys


def load(path, key):
    out = collections.defaultdict(list)
    for r in csv.DictReader(open(path, encoding='utf-8')):
        out[r['game'], r['condition']].append(float(r[key]))
    return out


def corr(x, y):
    mx, my = st.mean(x), st.mean(y)
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    return sxy / (sum((a - mx) ** 2 for a in x) * sum((b - my) ** 2 for b in y)) ** 0.5


root = sys.argv[1]
for key in ('engagement', 'functionality', 'continue_playing', 'total'):
    h, a = load(f'{root}/human_scores.csv', key), load(f'{root}/ai_scores.csv', key)
    builds = sorted(h)
    x, y = [st.mean(h[b]) for b in builds], [st.mean(a[b]) for b in builds]
    print(f'{key}: r={corr(x, y):.2f}  真人 {st.mean(x):.2f}（同版本标准差 {st.mean(map(st.stdev, h.values())):.2f}）  AI {st.mean(y):.2f}（{st.mean(map(st.stdev, a.values())):.2f}）')
print('改版减原版（总分）：')
h, a = load(f'{root}/human_scores.csv', 'total'), load(f'{root}/ai_scores.csv', 'total')
for g in sorted({b[0] for b in h}):
    d = [st.mean(s[g, 'Modified']) - st.mean(s[g, 'Original']) for s in (h, a)]
    print(f'  {g}: 真人 {d[0]:+.2f}  AI {d[1]:+.2f}')
