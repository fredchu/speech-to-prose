#!/usr/bin/env python3
"""把整理好的散文切成句子，從逐字稿 srt 的時間軸替每句找時間，輸出 WebVTT。

用途：給「跟讀」閱讀器（如 Tandem）用。閱讀器以字幕文字在書中做精確比對來標字，
所以字幕文字必須就是書上的文字——不能直接拿 ASR 原文（有錯字、贅詞）。

對齊：散文與 srt 各自正規化（只留字母數字），以 difflib 求相同區塊，
散文每個字對到 srt 的字位置，再換成該 cue 內按字數內插的時間。
"""
import argparse, difflib, re, sys
from pathlib import Path

TS = re.compile(r'^\[\d{2}:\d{2}(?::\d{2})?\]\s*')


def norm(s):
    return ''.join(ch.lower() for ch in s if ch.isalnum())


def parse_srt(text):
    out = []
    for block in re.split(r'\n\s*\n', text.replace('\r', '').strip()):
        m = re.search(r'(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)\s*\n([\s\S]+)', block)
        if m:
            g = [int(x) for x in m.groups()[:8]]
            out.append((g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000, g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000, m.group(9)))
    return out


def sentences(md, max_len):
    out, fence = [], False
    for line in md.splitlines():
        s = line.strip()
        if s.startswith('```'):
            fence = not fence
            continue
        if fence or not s or s.startswith(('#', '>', '---')):
            continue
        s = TS.sub('', s)
        for sent in re.findall(r'[^。！？!?；;…]+[。！？!?；;…」』”）)]*', s):
            sent = sent.strip()
            while len(sent) > max_len:
                cut = max(sent.rfind(p, 0, max_len) for p in '，,、：:')
                if cut < max_len // 3:
                    break
                out.append(sent[:cut + 1].strip())
                sent = sent[cut + 1:].strip()
            if norm(sent):
                out.append(sent)
    return out


def fmt(t):
    h, r = divmod(max(t, 0), 3600)
    m, s = divmod(r, 60)
    return f'{int(h):02d}:{int(m):02d}:{s:06.3f}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('srt')
    ap.add_argument('prose')
    ap.add_argument('--out', help='預設與 prose 同名 .vtt')
    ap.add_argument('--max-len', type=int, default=60, help='單句超過此字數就在逗號處再切')
    a = ap.parse_args()

    cues = parse_srt(Path(a.srt).read_text(encoding='utf-8'))
    if not cues:
        sys.exit('srt 讀不到任何字幕')
    A, at = [], []  # srt 正規化字串，與每字時間
    for st, en, txt in cues:
        n = norm(txt)
        for i, ch in enumerate(n):
            A.append(ch)
            at.append(st + (en - st) * i / max(len(n), 1))
    A = ''.join(A)

    sents = sentences(Path(a.prose).read_text(encoding='utf-8'), a.max_len)
    P, owner = [], []
    for k, s in enumerate(sents):
        n = norm(s)
        P.append(n)
        owner += [k] * len(n)
    P = ''.join(P)

    sm = difflib.SequenceMatcher(None, P, A, autojunk=False)
    blocks = [b for b in sm.get_matching_blocks() if b.size]
    matched = sum(b.size for b in blocks)
    # 每個散文字 → srt 字位置：區塊內直接對應，區塊之間線性內插
    pts = [(0, 0)] + [(b.a + i, b.b + i) for b in blocks for i in (0, b.size - 1)] + [(len(P), len(A))]
    pos = [0.0] * len(P)
    j = 0
    for i in range(len(P)):
        while j + 1 < len(pts) and pts[j + 1][0] <= i:
            j += 1
        (p0, a0), (p1, a1) = pts[j], pts[min(j + 1, len(pts) - 1)]
        pos[i] = a0 if p1 == p0 else a0 + (a1 - a0) * (i - p0) / (p1 - p0)
    tm = lambda i: at[min(int(pos[i]), len(at) - 1)]

    starts, i = [], 0
    for s in sents:
        starts.append(tm(i))
        i += len(norm(s))
    for k in range(1, len(starts)):  # 單調
        starts[k] = max(starts[k], starts[k - 1])
    end_all = cues[-1][1]
    lines = ['WEBVTT', '']
    for k, s in enumerate(sents):
        en = starts[k + 1] if k + 1 < len(sents) else end_all
        if en <= starts[k]:
            en = starts[k] + 0.3
        lines += [f'{fmt(starts[k])} --> {fmt(en)}', s, '']
    out = Path(a.out) if a.out else Path(a.prose).with_suffix('.vtt')
    out.write_text('\n'.join(lines), encoding='utf-8')
    print(f'句數={len(sents)} 散文字={len(P)} srt字={len(A)} 吻合={matched / max(len(P), 1):.2f} '
          f'首={fmt(starts[0])} 尾={fmt(starts[-1])} → {out}')


if __name__ == '__main__':
    main()
