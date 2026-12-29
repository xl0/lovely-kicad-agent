"""`kb cost`: what the parts of a design cost, for several numbers of boards. `design` is what read.py writes."""
import collections
import textwrap

from .check import identify, lines_of, number, ref_order
from .data import KIND, age, count, price


def few(refs):
    refs = sorted(refs, key=ref_order)
    return ' '.join(refs[:4]) + (f' +{len(refs) - 4}' if len(refs) > 4 else '')


def cost(parts, design, boards):
    """The answer's lines. One line for each number that is ordered, however many lines of the design have it."""
    lines, skipped = lines_of(design)
    boards = sorted(set(boards))
    refs, rows, values = collections.defaultdict(list), {}, collections.defaultdict(list)
    without, by_name = collections.defaultdict(list), set()    # {why there is no price: what}
    for line in lines:
        if line.drawn():
            skipped['copper of the board'] += len(line.refs)
            continue
        identify(parts, line, len(line.refs) * boards[-1])
        n = number(line)
        if n and line.row and price(line.row, 1) is not None:
            refs[n] += line.refs
            rows[n] = line.row
            values[n] += [line.part['value']] if line.part['value'] not in values[n] else []
            by_name |= {n} if line.by_name else set()
            continue
        why = ('no price in the snapshot' if line.row else 'number not in the snapshot' if n else
               'part number not in the snapshot' if line.mpns else 'no order number')
        without[why].append(f'{few(line.refs)} ({f"C{n}, " if n else ""}{line.part["value"]})')
    of_one = {n: [price(rows[n], len(refs[n]) * b) * len(refs[n]) for b in boards] for n in rows}    # {number: dollars a board, for each of `boards`}
    missing = sum(len(line.refs) for line in lines if not line.drawn()) - sum(map(len, refs.values()))
    dollars = lambda row: ''.join(f'{x:>10.{2 if x >= 100 else 4}f}' for x in row)
    out = [f'{design["project"].split("/")[-1]}: {sum(map(len, refs.values()))} parts a board with a price, {len(rows)} numbers' +
           (f'; {missing} PARTS WITHOUT ONE, see below' if missing else '') + '.',
           f'Dollars for ONE board, each number at the price step of all its pieces together; the dearest of {boards[-1]} boards first.', '',
           f'{"boards:":>16}' + ''.join(f'{b:>10}' for b in boards)]
    for n in sorted(rows, key=lambda n: (-of_one[n][-1], n)):
        out.append(f'{len(refs[n]):>4} x {f"C{n}":<9}{dollars(of_one[n])}  {rows[n]["mfr"]}, {KIND[rows[n]["basic"]]}: {" / ".join(values[n])}, {few(refs[n])}')
    sums = [sum(of_one[n][i] for n in rows) for i in range(len(boards))]
    out += [f'{"one board":>16}' + ''.join(f'{s:>10.2f}' for s in sums), f'{"all boards":>16}' + ''.join(f'{s * b:>10.2f}' for s, b in zip(sums, boards))]
    if without:
        out += ['', f'NOT IN THE SUMS, {missing} part{"s" * (missing != 1)} a board:']
        out += [textwrap.fill(f'{why}: {"; ".join(what)}', 110, initial_indent='  ', subsequent_indent='    ', break_long_words=False, break_on_hyphens=False)
                for why, what in without.items()]
    if short := [(n, b) for n in rows for b in boards if rows[n]['stock'] < len(refs[n]) * b]:
        first = {n: b for n, b in reversed(short)}    # the fewest boards it is short for
        out += ['', 'SHORT OF STOCK by these old figures (`kb show C.. --live`, `kb check --live`):']
        out += [f'  C{n} {rows[n]["mfr"]}: {count(rows[n]["stock"])} in stock, {len(refs[n]) * b} needed for {b} boards' for n, b in sorted(first.items(), key=lambda i: i[1])]
    out.append('')
    if by_name:
        out.append(textwrap.fill(f'By part number, no order number in the design: {" ".join(f"C{n}" for n in sorted(by_name))}.', 110, subsequent_indent='  '))
    extended = sum(p['basic'] == 0 for p in rows.values())
    out.append(f'Not in it: the circuit board, assembly and its one-time fee for each extended kind ({extended} here; the fee is not in these data), '
               'spare parts and what the machine loses, shipping, customs.')
    if rows:
        ages = [age(p) for p in rows.values()]
        out.append(f'Prices are {min(ages)} to {max(ages)} days old. Whether each number buys the right part: `kb check`.')
    if skipped:
        out.append('Left out: ' + ', '.join(f'{n} {what}' for what, n in skipped.items()) + '.')
    return out
