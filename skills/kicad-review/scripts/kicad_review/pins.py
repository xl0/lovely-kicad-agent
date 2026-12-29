"""A part's pins against the pin table of its data sheet, read from the PDF's text. Says of every pin one of: agrees; the data sheet
has it otherwise, with the line that says so; not found, look yourself. What it did not find is never told as right."""
import collections
import os
import re
import subprocess

from .design import natural

FOOTNOTE = re.compile(r'\(\d\)|[*†‡]')


class Scan(SystemExit):
    """A PDF without text."""


def pages(path):
    """The text of each page, laid out as printed."""
    if not os.path.isfile(path):
        raise SystemExit(f'kr: no file {path}')
    if path.lower().endswith('.txt'):
        return open(path, errors='replace').read().split('\f')
    with open(path, 'rb') as f:
        if f.read(5) != b'%PDF-':
            raise SystemExit(f'kr: {path} is no PDF (a web page that a site gave instead?)')
    told = subprocess.run(['pdftotext', '-layout', path, '-'], capture_output=True, text=True, errors='replace')
    if told.returncode:
        raise SystemExit(f'kr: pdftotext: {told.stderr.strip()[:300]}')
    if len(told.stdout.strip()) < 200:
        raise Scan(f'kr: {path} has no text (a scan, {told.stdout.count(chr(12))} pages): look at its pages as pictures: pdftoppm -r 110 -f 1 -l 5 -png {path} {os.path.dirname(path) or "."}/page')
    return told.stdout.split('\f')


def plain(name):
    """A name without what is written differently here and there: '~{CS}/SS', 'CS#', 'nCS', 'V_{DD}' -> their letters, digits, + and -."""
    name = re.sub(r'~\{([^}]*)\}', r'\1', name).replace('_{', '').replace('}', '')
    name = re.sub(r'[^A-Z0-9+\-]', '', FOOTNOTE.sub('', name).upper().replace('–', '-').replace('−', '-'))
    if m := re.fullmatch(r'(UP|HS|FS|USB|USBH?S?|)(\d*)D([+\-PMN])(\d*)', name):  # the two lines of USB: USB4D-, D4-, DM4
        return f'{"UP" if m[1] == "UP" else ""}D{m[2] or m[4]}{"+" if m[3] in "+P" else "-"}'
    if m := re.fullmatch(r'V(?:CC|DD|S)?([+-])', name):  # an amplifier's supplies: V+, VCC+
        return 'V' + m[1]
    return name


LONG = {'E': 'EMITTER', 'B': 'BASE', 'C': 'COLLECTOR', 'G': 'GATE', 'D': 'DRAIN', 'S': 'SOURCE', 'K': 'CATHODE', 'A': 'ANODE'}


def alternatives(name):
    """{'MODE/S-CONF', 'MODE', 'S-CONF'} in plain form. A single letter only as its word: letters alone stand everywhere in a data sheet."""
    whole = re.sub(r'~\{([^}]*)\}', r'\1', name)
    if whole.upper() in LONG:
        return {LONG[whole.upper()]}
    return {p for w in (whole, *re.split(r'[/,|()\s]+', whole)) if (p := plain(w))}


def numbers(token, known):
    """The pin numbers that a word of a table stands for: '5' '1,' '9-12' 'A4'. Empty if it is none of the part's."""
    token = token.strip(',;.:()')
    if token in known:
        return [token]
    if m := re.fullmatch(r'(\d+)\s*[-–]\s*(\d+)', token):
        found = [str(i) for i in range(int(m[1]), int(m[2]) + 1)] if int(m[1]) < int(m[2]) < int(m[1]) + 100 else []
        return found if found and all(f in known for f in found) else []
    if ',' in token:
        found = token.split(',')
        return found if all(f in known for f in found) else []
    return []


def cells_of(line):
    """[(where, word)] of a line; '2, 7' is one word."""
    line = re.sub(r'(?<=\d,)[ ]+(?=\d)', '', FOOTNOTE.sub('', line))
    return [(m.start(), m[0]) for m in re.finditer(r'\S+', line)]


def at_number(texts, num, column):
    """What stands around a pin's number in the number column of the pin table: its line, with the lines beside it if that has no name."""
    for i, page in texts:
        lines = page.split('\n')
        for k, line in enumerate(lines):
            if any(num in numbers(w, {num}) and abs(x - column) < 5 for x, w in cells_of(line)):
                tidy = lambda l: re.sub(r'\s{3,}', '   ', l.strip())
                return i, f'"{tidy(line)[:130]}" (above it "{tidy(lines[k - 1])[:60]}", below "{tidy(lines[k + 1])[:60]}")' if 0 < k < len(lines) - 1 else f'"{tidy(line)[:130]}"'
    return None


KINDS = re.compile(r'(I|O|P|G|A|AI|AO|AIO|DI|DO|DIO|IO|I/O|PWR|GND|S|OD|NC|[-–—•])$', re.I)


def drawn(head, at, on):
    """A line of a drawing has pins of both sides of the package: 'VC 1   8 VSW'. What belongs together there, as [({name: where}, [(numbers, column)])];
    None if it is no such line. One number between two names ('NFB 3   GND S') says nothing sure of either."""
    if not at or not on:
        return None
    first, final = on[0][1], on[-1][1]
    before, after = [w for x, w in head if x < first], [w for x, w in head if x > final]
    left, right = {a: x for a, x in at.items() if x < first}, {a: x for a, x in at.items() if x > final}
    if not (before and right) and not (left and len(after) == 1 and not KINDS.match(after[0])):
        return None
    if len(on) == 2 and before and after:
        return [side for side in ((left, on[:1]), (right, on[1:])) if side[0]]
    return []


def rows(page, names, known):
    """[(line, {plain name: where}, [(numbers, column)])] of the lines that look like a row of a pin table: a name and, before the description
    begins, a number."""
    found = []
    lines = page.split('\n')
    for text in lines:
        cells = cells_of(text)
        # the description begins where words follow each other at one blank, after the name and the numbers
        head, prose = cells[:14], 0
        for i in range(1, len(head)):
            prose = prose + 1 if head[i][0] - head[i - 1][0] - len(head[i - 1][1]) == 1 and re.fullmatch(r'[A-Za-z]?[a-z,.()-]+', head[i][1]) else 0
            if prose == 2:
                head = head[:max(i - 2, 1)]
                break
        on, at, beside = [], {}, []
        for i, (x, w) in enumerate(head):
            if n := numbers(w, known):
                on.append((n, x))
                beside += [t for _, t in head[max(i - 1, 0):i + 2]]
            for size in (1, 2, 3):  # 'V DD', as a subscript comes out
                joined = plain(''.join(t for _, t in head[i:i + size]))
                if joined in names and joined not in at and (size == 1 or head[min(i + size, len(head)) - 1][0] - x < 14):
                    at[joined] = x
            for part in alternatives(w):
                if part in names:
                    at.setdefault(part, x)
        tidy = re.sub(r'\s{3,}', '   ', text.strip())
        if (sides := drawn(head, at, on)) is not None:
            found += [(tidy, *side) for side in sides]
        elif on and at and not any(re.fullmatch(r'[-–−+±]?\d+\.\d+|[-–−±]\d+', w) for w in beside):  # volts and the like: another table
            found.append((tidy, at, on))
    return found


def compare_typed(part, path):
    """Against a table that somebody typed: 'NUMBER NAME' in a line, '5 SDA', '1,4 GND', '9-12 VOUT/SW'. For one unit of several the unit's
    number before a name may be left out in the symbol (1IN+, IN+)."""
    want = {q['num']: (q['name'], q['net']) for q in part['pins']}
    typed = {}
    with open(path, encoding='utf8') as f:
        for line in f:
            cells = re.sub(r'(?<=,)[ ]+(?=\w)', '', line.split('#')[0]).split(None, 1)
            if len(cells) == 2:
                m = re.fullmatch(r'(\d+)-(\d+)', cells[0])
                for num in [str(i) for i in range(int(m[1]), int(m[2]) + 1)] if m else cells[0].split(','):
                    typed[num] = cells[1].strip()
    if not typed:
        return [f'{path}: no line of the form "NUMBER NAME"']
    bare = lambda names: names | {re.sub(r'^\d', '', n) for n in names}
    lines, right = [], 0
    for num in sorted({*want, *typed}, key=natural):
        mine, theirs = want.get(num), typed.get(num)
        if mine is None:
            lines.append(f'MISSING {num} {theirs}: the symbol has no such pin')
        elif theirs is None:
            lines.append(f'NOT TYPED {num} {mine[0]} ({mine[1] or "open"})')
        elif bare(alternatives(mine[0])) & bare(alternatives(theirs)):
            right += 1
        else:
            lines.append(f'DIFFERS {num}: symbol {mine[0] or "(no name)"} ({mine[1] or "open"}), typed {theirs}')
    return [f'{right} of {len(want)} pins agree with what was typed', *lines]


PINS = re.compile(r'\b(?:pin|terminal|lead|ball)s?\s*(?:&\s*\w+\s*)?(?:config|descr|func|assign|defin|connect|out\b|name)|pinning|pin-?out', re.I)


def unread(texts, pdf):
    """Where to look when no page has the names as text: pages that speak of pins, best those that hold a picture of more than 15 cm²"""
    speaks = [i for i, t in enumerate(texts, 1) if PINS.search(t) and len(re.findall(r'\.{5,}\s*\d+\s*$', t, re.M)) < 4]  # no table of contents
    listed = subprocess.run(['pdfimages', '-list', pdf], capture_output=True, text=True).stdout if os.path.isfile(pdf) else ''
    pictures = set()
    for w in map(str.split, listed.split('\n')[2:]):
        if len(w) > 13 and w[2] == 'image' and all(n.isdigit() and int(n) for n in (w[0], w[3], w[4], w[12], w[13])) and int(w[3]) / int(w[12]) * int(w[4]) / int(w[13]) > 2.3:
            pictures.add(int(w[0]))
    both = [i for i in speaks if i in pictures]
    pages_of = lambda found: ', '.join(map(str, found[:6])) + (' ...' if len(found) > 6 else '')
    if both:
        said, first = f'the pin tables of this sheet are pictures, as it seems: look at page {pages_of(both)}', both[0]
    elif speaks:
        said, first = f'no table with these pin names as text; page {pages_of(speaks)} speaks of pins, perhaps by a drawing: look there', speaks[0]
    else:
        said, first = f'no table with these pin names in {len(texts)} pages, and none that speaks of pins: ' + (
            f'they may be in a large picture, on page {pages_of(sorted(pictures))}' if pictures else 'a drawing without words, or not the right sheet'), min(pictures, default='PAGE')
    return f'{said} (pdftoppm -r 110 -f {first} -l {first} -png {pdf} OUT), then type what stands there and give it with --typed'


def compare(part, path, only=None, column=None):
    """Lines that say how the pins of `part` (as in design.py) compare with the data sheet at `path`; `only`: page numbers to look at;
    `column`: which of the table's number columns is the package, from 1."""
    pdf = re.sub(r'\.txt$', '.pdf', path)
    want = {}
    for q in part['pins']:
        want.setdefault(q['num'], (q['name'], q['net']))
    names = {a for n, _ in want.values() for a in alternatives(n)}
    known = set(want)
    named = {num: alternatives(n) - known for num, (n, _) in want.items()}
    if sum(bool(n) for n in named.values()) < max(2, len(want) // 2):
        return ['the symbol does not name its pins: compare by eye']
    texts = pages(path)
    score = {}
    for i, page in enumerate(texts, 1):
        if only and i not in only:
            continue
        table = rows(page, names, known)
        hit = {num for _, at, on in table for ns, _ in on for num in ns if set(at) & named[num]}  # a name with its number, as the symbol has it
        if hit or only and table:
            score[i] = (len(hit), table)
    if not score:
        return [unread(texts, pdf)]
    best = max(n for n, _ in score.values())
    use = sorted(score)
    # A table that goes on over the next page: its pages stand together. Of several, the group with most of the names
    groups = []
    for i in sorted(score):
        if groups and i - groups[-1][-1] == 1:
            groups[-1].append(i)
        else:
            groups.append([i])
    if not only:
        use = max(groups, key=lambda g: (sum(score[i][0] for i in g), -g[0]))
        if best < 2:
            return [unread(texts, pdf)]
    table = [(i, *row) for i in use for row in score[i][1]]
    # Columns: one for each package. The one that agrees with the symbol most is the package drawn; what agrees only elsewhere is told
    columns = collections.Counter()
    for _, _, at, on in table:
        for a in at:
            for c, (ns, _) in enumerate(on):
                columns[c] += sum(a in named.get(n, ()) for n in ns)
    column = column - 1 if column else columns.most_common(1)[0][0] if columns else 0
    most = max((n for n in range(1, 9) if 2 * sum(len(on) >= n for *_, on in table) >= len(table)), default=1)  # stray numbers make no column
    where = collections.Counter(on[column][1] for _, _, at, on in table if column < len(on) and any(set(at) & named.get(n, set()) for n in on[column][0]))
    where = where.most_common(1)[0][0] if where else 0
    right, wrong, unknown = [], [], []
    for num in sorted(want, key=natural):
        name, net = want[num]
        mine = [(i, text, on) for i, text, at, on in table if set(at) & named[num]]
        mine.sort(key=lambda m: -score[m[0]][0])  # quoted from the page that has most of the pins, not from the drawing
        cells = [(i, text, on[column][0] if column < len(on) else on[-1][0], [n for ns, _ in on for n in ns]) for i, text, on in mine]
        if not named[num] or not mine:
            seen = at_number([(i, texts[i - 1]) for i in use], num, where)
            unknown.append(f'{num} {name or "(no name)"} ({net or "open"})' + (f': page {seen[0]} has at {num}: {seen[1]}' if seen else ': its number is not in the table either'))
        elif any(num in ns for _, _, ns, _ in cells):
            right.append(num)
        elif any(num in all_ for *_, all_ in cells):
            i, text, *_ = next(c for c in cells if num in c[3])
            wrong.append(f'{num} {name} ({net or "open"}): agrees only with the column of another package. Page {i}: "{text[:150]}"')
        elif (sum(n == name for n, _ in want.values()) > 1 or re.match(r'(P|A|D)?GND|VSS|E?PAD|EP$|TAB', name.upper())) and not at_number([(i, texts[i - 1]) for i in use], num, where):
            unknown.append(f'{num} {name} ({net or "open"}): this number is not in the table (the pad below the chip?)')
        else:
            i, text, *_ = cells[0]
            wrong.append(f'{num} {name} ({net or "open"}): the data sheet has it otherwise. Page {i}: "{text[:150]}"')
    lines = [f'{len(right)} of {len(want)} pins agree with the table on page {", ".join(map(str, use))}: {" ".join(right)}']
    if len(right) < 0.4 * sum(map(bool, named.values())):
        return [lines[0], f'So few agree that this is another part, another package, or a table this can\'t read: that says nothing about the design. Is it this part\'s data sheet? If so, look at the page, then --pages N, --column N, or type the table (NUMBER NAME in a line) and give it with --typed:',
                f'  pdftoppm -r 110 -f {use[0]} -l {use[-1]} -png {pdf} PAGE']
    if wrong:
        lines.append((f'The table has {most} columns of numbers, one for each package; column {column + 1} was taken, --column N for another. ' if most > 1 else '') +
                     'Look at each line below on its page. Misread? --pages N, or type the table (NUMBER NAME in a line) and give it with --typed')
    lines += ['DIFFERS ' + w for w in wrong]
    lines += ['READ YOURSELF ' + u for u in unknown]
    lines.append(f'The page as a picture: pdftoppm -r 110 -f {use[0]} -l {use[-1]} -png {pdf} PAGE')
    return lines
