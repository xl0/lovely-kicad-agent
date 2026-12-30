"""`kc steer`: a word to a search of `kc route` that is at work. The router reads a file between two rounds (router.cpp, `hear`); here is what goes in there,
and what the router tells in return. In a plan's directory: `steer.words`, all that was said, and `steer{k}.txt`, the same in numbers for search k."""
import glob
import json
import os
import re
import time

from .facts import names as some
from .session import Problem

AROUND = 5  # mm: what to look at of a place that is fought for
HOW = "'spare 5V=8' (its filled copper is dearer for others), 'keep 80,50,95,60:B.Cu' (nothing new there if there is any other way), 'first SDA' (as it likes best, others give way), 'leave SDA' (only if room is left in the end), 'finish'"


def listening(d, k, text, layers):
    """The file that search k listens to, with what was said before. text: its snapshot"""
    known = dict(k=str(k), nets={w[3]: w[1] for w in map(str.split, text.split('\n')) if w and w[0] == 'net'}, layers=layers)
    with open(f'{d}/steering.json', 'w') as f:
        json.dump(known, f)
    path = f'{d}/steer{k}.txt'
    with open(path, 'w') as f:
        f.writelines(line for w in said(d) if w != 'finish' for line in in_numbers(w, known, False))
    return path


def said(d):
    if not os.path.exists(f'{d}/steer.words'):
        return []
    with open(f'{d}/steer.words') as f:
        return f.read().splitlines()


def in_numbers(word, known, strict=True):
    """The router's lines for a word. strict: a net that this search does not have is a mistake, not one of another search"""
    from .route import SPARED, box_of, dearer, matching
    what, _, of = word.strip().partition(' ')
    of = of.strip()

    def nets(pattern):
        try:
            return [known['nets'][n] for n in sorted(matching([pattern.replace(' ', '_')], known['nets']))]
        except Problem:
            if strict:
                raise Problem(f'steer {word!r}: this search has no net {pattern!r}') from None
            return []
    if what == 'finish' and not of:
        return ['finish\n']
    if what in ('first', 'leave') and of:
        return [f'{what} {n}\n' for n in nets(of)]
    if what == 'spare' and of:
        name, equals, times = of.rpartition('=')
        return [f'spare {n} {dearer(times) if equals else SPARED}\n' for n in nets(name if equals else of)]
    if what == 'keep' and of:
        place, _, on = of.partition(':')
        x1, y1, x2, y2 = box_of(place, 'keep')
        on = [x.removesuffix('.Cu') for x in on.split(',')] if on else known['layers']
        if strange := sorted(set(on) - set(known['layers'])):
            raise Problem(f'steer {word!r}: no copper layer {some(strange)}')
        return [f'keep {x1} {y1} {x2} {y2} {sum(1 << known["layers"].index(x) for x in on)}\n']
    raise Problem(f'steer {word!r}: say one of {HOW}')


def steer(s, words, number=None):
    """Tells the search at work for the project of Session `s`. Returns the lines to tell"""
    from .route import plans
    at_work = {int(os.path.basename(os.path.dirname(p))): os.path.dirname(p) for p in glob.glob(f'{glob.escape(plans(s.project))}/*/steering.json') if not os.path.exists(f'{os.path.dirname(p)}/plan.json')}
    if number is not None:
        at_work = {n: d for n, d in at_work.items() if str(n) == number}
    if len(at_work) != 1:
        raise Problem('no search is at work' + (f' for plan {number}' if number else '') if not at_work else f'several searches are at work: say which, --plan {" or ".join(map(str, sorted(at_work)))}')
    (n, d), = at_work.items()
    with open(f'{d}/steering.json') as f:
        known = json.load(f)
    lines = [line for w in words for line in in_numbers(w, known)]  # all or nothing
    with open(f'{d}/steer.words', 'a') as f:
        f.writelines(w.strip() + '\n' for w in words)
    with open(f'{d}/steer{known["k"]}.txt', 'a') as f:
        f.write(''.join(lines))
    for _ in range(50):
        time.sleep(0.1)
        logs = [open(x).read() for x in glob.glob(f'{glob.escape(d)}/router{known["k"]}.*.log')]
        if logs and all(re.search(rf'^(heard|deaf|late): {re.escape(lines[-1].strip())}\b', x, re.M) for x in logs):
            deaf = [w for w in words if any(f'deaf: {line.strip()}\n' in x for line in in_numbers(w, known) for x in logs)]
            if late := any(re.search('^late: ', x, re.M) for x in logs):
                deaf = [w for w in words if w.strip() != 'finish']
            why = 'it only betters what is laid by now, and heeds nothing but finish. `kc route --from` goes on from its plan' if late else 'a net with a zone, or one that is not laid here'
            if deaf:
                kept = [w for w in said(d) if w not in {x.strip() for x in deaf}]
                with open(f'{d}/steer.words', 'w') as f:
                    f.writelines(w + '\n' for w in kept)
            return [f'plan {n} has heard it' + (f', but does nothing for {some(deaf)}: {why}' if deaf else '')]
    return [f'plan {n} hears it between its next two rounds']


def state(log):
    """What a router's log says, for who may help: where it stands, and where judgement is asked for"""
    rounds = re.findall(r'round (\d+): (\d+) nets in conflict', log)
    now = log.rpartition('\nnow:\n')[2] if '\nnow:\n' in log else ''
    legal = re.search(r'^legal: .*?(\d+) open', log, re.M)
    out = [f'bettering what is laid, {legal[1]} lines open as yet' if legal else f'round {rounds[-1][0]}, {rounds[-1][1]} nets still in conflict' if rounds else 'the first round']
    if cuts := re.findall(r'^cuts: (.+)$', now, re.M):
        out.append(f'AS IT LOOKS NOW it cuts filled copper of others: {cuts[-1]} mm')
    fights = re.findall(r'^fight: (\S+) (\S+) (.+)$', now, re.M)
    out += [f'NO ROOM FOR ALL round {float(x):.0f},{float(y):.0f}: {some(who.split(), 8)} (kc look --area {float(x) - AROUND:.0f},{float(y) - AROUND:.0f},{float(x) + AROUND:.0f},{float(y) + AROUND:.0f} shows what is fixed there)' for x, y, who in fights[:2]]
    if none := re.findall(r'^noway: (\S+) (\S+) (\S+)$', now, re.M):
        out.append(f'NO WAY AT ALL: {some([f"{n} (from {float(x):.0f},{float(y):.0f})" for n, x, y in none], 4)}')
    return '. '.join(out) + ('. `kc steer` can help it' if len(out) > 1 and '\nlegal: ' not in log else '')
