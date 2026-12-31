"""The parts database: a community snapshot of JLCPCB's assembly parts (github.com/CDFER/jlcpcb-parts-database). Its code is MIT,
its data has no licence: the person downloads it for themselves, into their cache directory, and nothing of it is shipped.
From it an index with numbers instead of text is built once, beside it in the cache; all questions go to the index."""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request

from . import spec

URL = 'https://cdfer.github.io/jlcpcb-parts-database/jlcpcb-components.sqlite3'
SIZE = '516 MB'
AGENT = 'kicad-parts/0'
VERSION = '6'

CACHE = os.environ.get('KICAD_PARTS_CACHE') or os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'), 'kicad-parts')
SOURCE = os.environ.get('KICAD_PARTS_DB') or os.path.join(CACHE, 'jlcpcb-components.sqlite3')
INDEX = os.path.join(CACHE, 'index.sqlite3')

# `basic`: 2 basic, 1 preferred extended (both without the fee per kind), 0 extended
COLUMNS = ('lcsc', 'cls', 'value', 'volts', 'tol', 'diel', 'watts', 'amps', 'mfr', 'key', 'maker', 'pkg', 'sub', 'basic', 'stock',
           'price', 'fetched', 'descr', 'colour', 'datasheet', 'attrs')


def key(mfr):
    """A maker's part number as it is looked up."""
    return re.sub(r'\s', '', mfr or '').upper()


def missing():
    return (f'no parts database at {SOURCE}. `kb fetch` downloads {SIZE} into {CACHE} (a community snapshot of JLCPCB\'s parts list, '
            'its data without a licence, for the person\'s own use): ask the person first.')


def fetch():
    os.makedirs(CACHE, exist_ok=True)
    part = SOURCE + '.part'
    request = urllib.request.Request(URL, headers={'User-Agent': AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as r, open(part, 'wb') as f:
            total, done = int(r.headers.get('Content-Length') or 0), 0
            while block := r.read(1 << 20):
                f.write(block)
                done += len(block)
    except OSError as e:
        sys.exit(f'kb: not fetched from {URL}: {e}')
    if total and done != total:
        sys.exit(f'kb: the download broke off at {done >> 20} of {total >> 20} MB: run it again')
    os.replace(part, SOURCE)
    print(f'{done >> 20} MB at {SOURCE}')
    index()


def classify(cat, sub):
    text = sub or cat
    for cls, pattern in (('bead', r'Ferrite Bead'), ('R', r'^(?!Photo).*Resistor(?!.*(Network|Array))'), ('C', r'Capacitor(?!.*(Network|Array|Filter))(?<!Diodes - Variable Capacitance)'),
                         ('L', r'Inductor(?!.*Accessor)'), ('led', r'\bLEDs?\b(?!.*(Driver|Segment))|Light Emitting|LED Indication'), ('diode', r'Diode|TVS|Rectifier'),
                         ('osc', r'Oscillator(?!s?[\),])|TCXO|VCXO'), ('xtal', r'Crystals?\b(?! Filter)')):
        if re.search(pattern, text):
            return cls
    return ''


def kind_of(sub, descr, a, known):
    """The subcategory of a part that has none: a quarter of them; their description ends with it."""
    if sub and sub != 'Global Sourcing Parts':
        return sub
    words = (descr or '').removesuffix(' ROHS').split()
    for i in range(len(words)):
        if (end := ' '.join(words[i:])) in known:
            return end
    if 'Resistance' in a and 'Power(Watts)' in a:
        return 'Chip Resistor - Surface Mount'
    if 'Capacitance' in a and 'Temperature Coefficient' in a:
        return 'Multilayer Ceramic Capacitors MLCC - SMD/SMT'
    return ''


def row(r, known):
    lcsc, cat, sub, mfr, package, maker, library, preferred, descr, stock, price, attributes, fetched, datasheet = r
    a = json.loads(attributes or '{}')
    sub = kind_of(sub, descr, a, known)
    cls = classify(cat, sub)
    value = volts = tol = watts = amps = None
    colour = a.get('Illumination Color') or a.get('Emitted Color')
    if cls == 'R':
        value = spec.ohms(a.get('Resistance'))
        watts = spec.watts(a.get('Power(Watts)'))
    elif cls == 'C':
        value = spec.farads(a.get('Capacitance'))
    elif cls == 'L':
        value = spec.henries(a.get('Inductance'))
        amps = spec.amperes(a.get('Current Rating'))
    elif cls == 'bead':
        value = spec.ohms((a.get('Impedance @ Frequency') or '').split('@')[0]) if (a.get('Impedance @ Frequency') or '').endswith('@100MHz') else None
        amps = spec.amperes(a.get('Current Rating'))
    elif cls in ('xtal', 'osc'):
        value = spec.hertz(a.get('Frequency'))
    if cls in ('R', 'C', 'L', 'bead'):
        volts = spec.rating(a.get('Voltage Rating') or a.get('Voltage-Supply(Max)'))
        tol = spec.percent(a.get('Tolerance'))
        if cls == 'C' and tol is None and value and (m := re.fullmatch(r'±([\d.]+[pn]F)', a.get('Tolerance') or '')):
            tol = 100 * spec.farads(m[1]) / value
    diel = spec.dielectric(a.get('Temperature Coefficient')) if cls == 'C' else None
    return (lcsc, cls, value, volts, tol, diel, watts, amps, mfr, key(mfr), maker, package, sub or cat,
            2 if library == 'base' else 1 if preferred else 0, stock, price, fetched, descr, colour, datasheet,
            ' '.join(str(v) for v in a.values()))


def stamp():
    s = os.stat(SOURCE)
    return f'{VERSION} {s.st_size} {s.st_mtime_ns}'


def index():
    """The index, built if the database is another than the one it was built from."""
    if not os.path.exists(SOURCE):
        sys.exit(f'kb: {missing()}')
    want = stamp()
    if os.path.exists(INDEX):
        db = sqlite3.connect(INDEX)
        try:
            if db.execute('select stamp from made').fetchone()[0] == want:
                return db
        except sqlite3.Error:
            pass
        db.close()
    print('(first use of this database: building the index, a minute or two)', file=sys.stderr, flush=True)
    os.makedirs(CACHE, exist_ok=True)
    new = f'{INDEX}.{os.getpid()}'
    if os.path.exists(new):
        os.remove(new)
    source = sqlite3.connect(f'file:{urllib.request.pathname2url(os.path.abspath(SOURCE))}?mode=ro&immutable=1', uri=True)
    db = sqlite3.connect(new)
    db.execute(f'create table parts({", ".join(COLUMNS)}, primary key(lcsc)) without rowid')
    known = {s for s, in source.execute("select distinct subcategory from jlc_components where subcategory != ''")}
    rows = source.execute('select lcsc, category, subcategory, mfr, package, manufacturer, library_type, preferred, description, stock, price, '
                          'attributes, fetched_at, datasheet from jlc_components')
    db.executemany(f'insert into parts values({",".join("?" * len(COLUMNS))})', (row(r, known) for r in rows))
    db.execute('create index by_value on parts(cls, value)')
    db.execute('create index by_key on parts(key)')
    db.execute("create virtual table words using fts5(text, content='', tokenize=\"unicode61 tokenchars '.-'\", prefix='2 3')")
    db.execute("insert into words(rowid, text) select lcsc, mfr || ' ' || maker || ' ' || sub || ' ' || descr || ' ' || pkg || ' ' || attrs from parts")
    db.execute('create table made(stamp)')
    db.execute('insert into made values(?)', (want,))
    db.commit()
    db.close()
    os.replace(new, INDEX)
    return sqlite3.connect(INDEX)


class Parts:
    def __init__(self):
        self.db = index()
        self.db.row_factory = sqlite3.Row
        self.today = {}    # {number: stock} of those whose page was asked

    def get(self, lcsc):
        return self.db.execute('select * from parts where lcsc = ?', (lcsc,)).fetchone()

    def named(self, mfr):
        """Every part whose maker's number is exactly this."""
        return self.db.execute('select * from parts where key = ?', (key(mfr),)).fetchall()

    def attributes(self, lcsc):
        """{name: value} as the source has them."""
        source = sqlite3.connect(f'file:{urllib.request.pathname2url(os.path.abspath(SOURCE))}?mode=ro&immutable=1', uri=True)
        found = source.execute('select attributes from jlc_components where lcsc = ?', (lcsc,)).fetchone()
        return json.loads(found[0] or '{}') if found else {}

    def near(self, mfr, n=3):
        """Parts whose maker's number begins with this one."""
        k = key(mfr)
        return self.db.execute('select * from parts where key >= ? and key < ? order by basic desc, stock desc limit ?', (k, k + '\uffff', n)).fetchall()

    def of_value(self, cls, value):
        span = abs(value) * 1e-3
        return self.db.execute('select * from parts where cls = ? and value between ? and ?', (cls, value - span, value + span)).fetchall()

    def with_words(self, words):
        """Parts with all of these words, or words that begin so."""
        query = ' '.join('"' + w.replace('"', '""') + '"*' for w in words)
        return self.db.execute('select * from parts where lcsc in (select rowid from words where words match ?)', (query,)).fetchall()


def price(part, n):
    """The price of one, when n are bought: from '1-499:0.0152,500-:0.0119'. None if the snapshot has none."""
    best = None
    for step in (part['price'] or '').split(','):
        m = re.match(r'(\d+)-\d*:([\d.]+)', step)
        if m and (best is None or int(m[1]) <= n):
            best = float(m[2])
    return best


def age(part):
    return max(0, int((time.time() - part['fetched']) // 86400))


KIND = {2: 'basic', 1: 'preferred', 0: 'extended'}


def count(n):
    return f'{n / 1e6:.1f}M' if n >= 1e6 else f'{n / 1e3:.0f}k' if n >= 1e4 else str(n)
