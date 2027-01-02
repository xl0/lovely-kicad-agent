"""`--live`: today's stock of a few picked parts, from JLCPCB's public part page. One at a time, with a pause, under a name of
its own and nothing about the person. A refusal is told, and nothing is tried against it."""
import json
import math
import re
import sys
import time
import urllib.request

from .data import AGENT

PAGE = 'https://jlcpcb.com/partdetail/C{}'
MOST = 10
PAUSE = 3


def read(page, lcsc):
    """{stock: for assembly, kind: basic | extended | None, mfr, package, described, price: steps as the snapshot writes them,
    '' if the page has none} as the page has them, or None."""
    text = ''.join(json.loads(f'"{m}"') for m in re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', page))
    at = text.find(f'"componentCode":"C{lcsc}","componentName"')
    stock = re.compile(r'"canPresaleNumber":(\d+)').search(text, at) if at >= 0 else None
    if not stock:
        return None
    def said(name, since=at):
        m = re.compile(rf'"{name}":"((?:[^"\\]|\\.)*)"').search(text, since)
        return m and json.loads(f'"{m[1]}"')
    steps = {}    # {from how many: (to how many, price of one)}
    for low, high, one in re.findall(rf'"componentCode":"C{lcsc}","startNumber":(\d+),"endNumber":(-?\d+),"productPrice":([\d.]+)', text):
        steps.setdefault(int(low), (high if int(high) > 0 else '', one))
    # the model stands before the number on the page
    before = text.rfind('"componentModelEn"', 0, at)
    return {'stock': int(stock[1]), 'kind': {'base': 'basic', 'expand': 'extended'}.get(said('componentLibraryType')),
            'mfr': said('componentModelEn', before) if before >= 0 and at - before < 400 else None,
            'package': said('componentSpecificationEn'), 'described': said('describe'),
            'price': ','.join(f'{low}-{high}:{one}' for low, (high, one) in sorted(steps.items()))}


def ask(numbers, most=MOST):
    """(number, what `read` gives or None, what went wrong or None) for each of the first `most` (None: all), one at a time with a pause.
    After a request that is not answered there are no more."""
    if (n := len(numbers[:most])) > MOST:
        print(f'(asking jlcpcb.com about {n} numbers, one every {PAUSE} s: {math.ceil(n * (PAUSE + 1) / 60)} min or so)', file=sys.stderr, flush=True)
    for i, lcsc in enumerate(numbers[:most]):
        if i:
            time.sleep(PAUSE)
        try:
            with urllib.request.urlopen(urllib.request.Request(PAGE.format(lcsc), headers={'User-Agent': AGENT}), timeout=30) as r:
                got = read(r.read().decode(errors='replace'), lcsc)
        except OSError as e:
            yield lcsc, None, f'not answered ({e}). Stopped: the person can look at {PAGE.format(lcsc)}'
            return
        yield lcsc, got, None if got else f'the page does not say (no such part, or the page has changed): {PAGE.format(lcsc)}'


def lines(numbers, unknown=()):
    """`unknown`: numbers the snapshot lacks, of which the page's own words are told too."""
    out = [f'Live, from jlcpcb.com, one part every {PAUSE} s:']
    for lcsc, got, wrong in ask(numbers):
        if wrong:
            out.append(f'  C{lcsc}: {wrong}')
            continue
        out.append(f'  C{lcsc}: stock {got["stock"]}' + (f', {got["kind"]}' if got['kind'] else '') +
                   (f', price {got["price"]}' if got['price'] else ', no price on the page'))
        if lcsc in unknown and got['described']:
            out.append(f'      {got["mfr"] or ""} package {got["package"]}: {got["described"].removesuffix(" ROHS")}')
    if len(numbers) > MOST:
        out.append(f'  only the first {MOST} of {len(numbers)}: it is for the parts picked, not for lists')
    return out
