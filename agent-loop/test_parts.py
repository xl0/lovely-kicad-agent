#!/usr/bin/env python3
"""The kicad-parts skill, without KiCad and without the real database: a tiny one of invented parts and an invented design.
`python3 agent-loop/test_parts.py`, standard library only."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(HERE, '..', 'skills', 'kicad-parts', 'scripts')
sys.path.insert(0, SKILL)
from kicad_parts import check, data, live, package, search, spec  # noqa: E402

MLCC = 'Multilayer Ceramic Capacitors MLCC - SMD/SMT'
RES = 'Chip Resistor - Surface Mount'
COLUMNS = ('lcsc', 'fetched_at', 'category', 'subcategory', 'mfr', 'package', 'manufacturer', 'library_type', 'preferred', 'description',
           'datasheet', 'stock', 'price', 'attributes')


def part(lcsc, sub, mfr, pkg, attributes, library='expand', preferred=0, stock=100000, price=0.01, descr=None, maker='Invented'):
    return (lcsc, 1700000000, sub and 'x', sub, mfr, pkg, maker, library, preferred, descr or f'{" ".join(attributes.values())} {pkg} {sub} ROHS',
            '', stock, f'1-:{price}', json.dumps(attributes))


def cap(value, volts, diel, tol='±10%'):
    return {'Capacitance': value, 'Voltage Rating': volts, 'Temperature Coefficient': diel, 'Tolerance': tol}


def res(value, tol='±1%'):
    return {'Resistance': value, 'Tolerance': tol, 'Power(Watts)': '62.5mW'}


PARTS = [
    part(101, MLCC, 'INV-CAP-BASIC', '0402', cap('100nF', '16V', 'X7R'), 'base', price=0.004),
    part(102, MLCC, 'INV-CAP-CHEAP', '0402', cap('100nF', '25V', 'X7R'), price=0.001),
    part(103, MLCC, 'INV-CAP-LOW', '0402', cap('100nF', '6.3V', 'X5R'), 'base', price=0.0005),
    part(104, MLCC, 'INV-CAP-BIG', '0805', cap('10uF', '25V', 'X5R'), 'base'),
    part(105, MLCC, 'INV-CAP-FEW', '0402', cap('1uF', '16V', 'X7R'), stock=1),
    part(106, MLCC, 'INV-CAP-MANY', '0402', cap('1uF', '25V', 'X7R')),
    part(201, RES, 'INV-10K', '0402', res('10kΩ'), 'base'),
    part(202, '', 'INV-100K', '0402', res('100kΩ'), 'base', descr=f'100kΩ 0402 {RES} ROHS'),    # no subcategory, as a quarter of the real ones
    part(302, 'Logic Gates', 'INVGATE1DBVR', 'SOT-23-5', {}, price=0.01, maker=''),
    part(301, 'Logic Gates', 'INVGATE1DBVR', 'SOT-23-5', {}, price=0.05),
    part(501, 'Crystals', 'INV-XTAL', 'SMD3225-4P', {'Frequency': '24MHz', 'Type': 'SMD crystal oscillator'}, price=0.01),
    part(502, 'Crystal Oscillators', 'INV-OSC', 'SMD3225-4P', {'Frequency': '24MHz', 'Voltage - Supply': '1.8V~3.3V'}, price=0.2),
    part(401, 'MEMS Microphones', 'INVMIC9', 'SMD-5P,4x3mm', {'Voltage - Supply': '1.8V'}, stock=3, price=1.5),
]


def design(**parts):
    def one(value, footprint, fields=None, **more):
        return {'value': value, 'footprint': footprint, 'datasheet': '', 'fields': fields or {}, 'dnp': False, 'no_bom': False, 'nets': [],
                'pads': 2, **more}
    return {'project': '/nowhere/invented', 'parts': {ref: one(*args) for ref, args in parts.items()}}


C0402, R0402 = 'Capacitor_SMD:C_0402_1005Metric', 'Resistor_SMD:R_0402_1005Metric'


class Numbers(unittest.TestCase):
    def test_units(self):
        self.assertEqual(spec.ohms('10m'), 0.01)
        self.assertEqual(spec.ohms('10M'), 1e7)
        self.assertEqual(spec.farads('4u7'), 4.7e-6)
        self.assertTrue(spec.dielectric_does('X7R', 'X5R'))
        self.assertFalse(spec.dielectric_does('X5R', 'X7R'))
        self.assertTrue(spec.dielectric_does('C0G', 'X7R'))

    def test_packages(self):
        for pkg, footprint, verdict in (
                ('SOT-23-5', 'SOT-353_SC-70-5', 'no'), ('SOT-26', 'SOT-23-6', 'yes'), ('SOT-23', 'SOT-23-5', 'no'),
                ('0402', '1005_C', 'yes'), ('0603', C0402, 'no'), ('SOIC-8', 'SOIC-8_3.9x4.9mm_P1.27mm', 'probable'),
                ('SOIC-8-208mil', 'SOIC-8_3.9x4.9mm_P1.27mm', 'no'), ('SOIC-8-150mil', 'SOIC-8_3.9x4.9mm_P1.27mm', 'yes'),
                ('QFN-32-EP(5x5)', 'QFN-32-1EP_5x5mm_P0.5mm_EP3.6x3.6mm', 'probable'), ('SON-8(5x6)', 'PQFN-8_L5.8-W4.9-P1.27-LS6.0', 'probable'),
                ('DFN1006-2', 'D_0402', 'probable'), ('DFN-2', 'D_0402', 'unsure'), ('SMD,P=1mm', 'JST_SH_SM04B', 'unsure'),
                ('SMD3215-2P', 'Crystal_SMD_3215-2Pin_3.2x1.5mm', 'probable')):
            self.assertEqual(package.fits(pkg, footprint)[0], verdict, f'{pkg} on {footprint}')

    def test_query(self):
        q = search.parse('10uF 25V X5R 0805')
        self.assertEqual((q.cls, q.volts, q.diel, q.package, q.words), ('C', 25, 'X5R', '0805', []))
        self.assertAlmostEqual(q.value, 1e-5)
        self.assertEqual(search.parse('600R@100MHz bead 0603').cls, 'bead')
        self.assertEqual(search.parse('LDO 3.3V SOT-23-5').words, ['LDO'])
        self.assertEqual((search.parse('crystal oscillator 24MHz').cls, search.parse('24MHz oscillator').cls), ('osc', 'osc'))

    def test_pads(self):
        def row(x, ys, w=0.8, h=0.25, start=1):
            return [[str(start + i), x, y, w, h] for i, y in enumerate(ys)]
        ys = [-1, -0.5, 0, 0.5, 1]
        land = row(-1.2, ys) + row(1.2, ys, start=6) + [['11', 0, 0, 1.2, 2]]
        self.assertEqual(package.by_pads('SON-10-EP(2.5x2.5)', land)[0], 'probable')
        self.assertEqual(package.by_pads('SON-10-EP(5x5)', land)[0], 'unsure')    # the pads end far inside
        self.assertEqual(package.by_pads('SON-8-EP(2.5x2.5)', land)[0], 'unsure')
        self.assertEqual(package.by_pads('SON-10-EP(2.5x2.5)', land[:-1])[0], 'unsure')    # no middle pad
        self.assertIsNone(package.by_pads('SOIC-8', land))
        self.assertEqual(package.by_pads('SON-10-EP(2.5x2.5)', land, [2.5, 2.5])[0], 'probable')
        self.assertEqual(package.by_pads('SON-10-EP(2.5x2.5)', land, [0.06, 0.06])[0], 'probable')    # a pin 1 mark, no outline
        self.assertEqual(package.by_pads('SON-10-EP(3.5x3.5)', land)[0], 'unsure')    # the pads end inside
        self.assertEqual(package.by_pads('SON-10-EP(3.5x3.5)', land, [3.5, 3.5])[0], 'probable')    # the outline has the size
        # an LGA: four pads and a ring (one pad in the middle of them), and the outline
        lga = [[str(n), x, y, 0.5, 0.5] for n, (x, y) in enumerate([(-1, -0.8), (-1, 0.8), (1, -0.8), (1, 0.8), (0, 0)], 1)]
        self.assertEqual(package.by_pads('LGA-5(3.5x2.7)', lga, [3.5, 2.65])[0], 'probable')
        self.assertEqual(package.by_pads('LGA-5(3.5x2.7)', lga, [2.65, 3.5])[0], 'probable')
        self.assertEqual(package.by_pads('LGA-5(3.5x2.7)', lga)[0], 'unsure')
        self.assertEqual(package.by_pads('LGA-6(3.5x2.7)', lga, [3.5, 2.65])[0], 'unsure')

    def test_balls_and_headers(self):
        for footprint in ('Package_BGA:Lattice_caBGA-256_14x14mm_Layout16x16_P0.8mm', 'x:CABGA-256_14x14mm_P0.8mm'):
            for pkg in ('CABGA-256', 'LFBGA-256(14x14)'):
                self.assertEqual(package.fits(pkg, footprint)[0], 'probable', f'{pkg} on {footprint}')
            self.assertEqual(package.fits('LFBGA-256(17x17)', footprint)[0], 'no')
            self.assertEqual(package.fits('CABGA-381', footprint)[0], 'no')
        grid = [[f'{r}{c}', c * 0.8, i * 0.8, 0.4, 0.4] for i, r in enumerate('ABCDEFGHJKLMNPRT') for c in range(16)]
        self.assertEqual(package.by_pads('CABGA-256', grid)[0], 'probable')
        self.assertEqual(package.by_pads('FBGA-256(14x14)', grid)[0], 'probable')
        self.assertEqual(package.by_pads('FBGA-256(23x23)', grid)[0], 'unsure')
        self.assertEqual(package.by_pads('CABGA-324', grid)[0], 'unsure')
        about = 'IDC Connectors Black IDC Header 2x5P 2.54mm 插件,P=2.54mm'
        self.assertEqual(package.header(about, 'Connector_IDC:IDC-Header_2x05_P2.54mm_Vertical')[0], 'probable')
        self.assertEqual(package.header(about, 'Connector_IDC:IDC-Header_2x08_P2.54mm_Vertical')[0], 'no')
        self.assertEqual(package.header(about, 'Connector_IDC:IDC-Header_2x05_P2.54mm_Horizontal')[0], 'unsure')
        pads = [[str(2 * i + j + 1), j * 2.54, i * 2.54, 1.7, 1.7] for i in range(5) for j in range(2)]
        self.assertEqual(package.header(about, 'my:IDC-Header 2.54', pads)[0], 'probable')
        self.assertIsNone(package.header(about, 'Connector_PinSocket_2.54mm:PinSocket_2x05_P2.54mm_Vertical'))

    def test_live_page(self):
        body = json.dumps('{"componentModelEn":"INV9","componentCode":"C9","componentName":"x","describe":"a \\"b\\" ROHS",'
                          '"componentSpecificationEn":"0402","canPresaleNumber":7,"componentLibraryType":"expand",'
                          '"prices":[{"componentCode":"C9","startNumber":10,"endNumber":-1,"productPrice":0.5},'
                          '{"componentCode":"C9","startNumber":1,"endNumber":9,"productPrice":0.75},'
                          '{"componentCode":"C8","startNumber":1,"endNumber":9,"productPrice":99}]}')[1:-1]
        got = live.read(f'<script>self.__next_f.push([1,"{body}"])</script>', 9)
        self.assertEqual((got['stock'], got['kind'], got['mfr'], got['package'], got['described']), (7, 'extended', 'INV9', '0402', 'a "b" ROHS'))
        self.assertEqual(got['price'], '1-9:0.75,10-:0.5')
        self.assertIsNone(live.read('<html>blocked</html>', 9))


class Commands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        source = os.path.join(cls.dir.name, 'parts.sqlite3')
        db = sqlite3.connect(source)
        db.execute(f'create table jlc_components({", ".join(COLUMNS)})')
        db.executemany(f'insert into jlc_components values({",".join("?" * len(COLUMNS))})', PARTS)
        db.commit()
        db.close()
        cls.env = {**os.environ, 'KICAD_PARTS_DB': source, 'KICAD_PARTS_CACHE': os.path.join(cls.dir.name, 'cache'),
                   'KICAD_PARTS_PYTHON': sys.executable}

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def kb(self, *args, env=None):
        r = subprocess.run([os.path.join(SKILL, 'kb'), *args], capture_output=True, text=True, env=env or self.env)
        return r.stdout + r.stderr

    def numbers(self, text):
        return [line.split()[0] for line in text.splitlines() if line.startswith('C')]

    def test_no_database(self):
        out = self.kb('find', '10k', env={**self.env, 'KICAD_PARTS_DB': '/nowhere/parts.sqlite3'})
        self.assertIn('ask the person first', out)

    def test_find(self):
        # 6.3 V does not do 16 V and X5R not X7R; basic before cheaper
        self.assertEqual(self.numbers(self.kb('find', '100nF 16V X7R 0402')), ['C101', 'C102'])
        self.assertEqual(self.numbers(self.kb('find', '100nF 0402', '--basic')), ['C103', 'C101'])
        self.assertEqual(self.numbers(self.kb('find', '100k 0402')), ['C202'])
        self.assertIn('without volts: 1 part', self.kb('find', '10uF 50V 0805'))
        self.assertIn('does not mean it is not sold', self.kb('find', 'XYZ123'))
        self.assertEqual(self.numbers(self.kb('find', 'microphone')), ['C401'])
        self.assertEqual(self.numbers(self.kb('find', '24MHz oscillator')), ['C502'])
        self.assertEqual(self.numbers(self.kb('find', '24MHz oscillator 3.3V 3225')), ['C502'])
        self.assertIn('without supply: 1', self.kb('find', '24MHz oscillator 5V'))
        self.assertEqual(self.numbers(self.kb('find', '24MHz crystal')), ['C501'])
        out = self.kb('find', 'INVGATE1DBVR')    # that number: the first listed before the cheaper one of no maker
        self.assertEqual([x.split()[0] for x in out.splitlines() if x.startswith(('C', 'other'))], ['C301', 'other'])
        self.assertIn('other maker: C302  INVGATE1DBVR (maker not named)', out)

    def test_show(self):
        self.assertIn('200000 needed: NOT enough', self.kb('find', 'C101', '--qty', '200000'))
        out = self.kb('show', 'C301', 'C999', '--footprint', 'SOT-353_SC-70-5')
        self.assertIn('on SOT-353_SC-70-5: no', out)
        self.assertIn('C999: not in the snapshot', out)

    def test_check(self):
        d = design(
            C1=('100nF', C0402, {'LCSC': 'C202'}),                      # a resistor's number
            C2=('100nF 25V', C0402, {'LCSC': 'C101'}),                  # 16 V part
            C3=('100nF', C0402, {'LCSC': 'C102'}),                      # fits; a basic one does the same
            C4=('100nF', C0402),                                        # no number
            C5=('100nF', C0402, {}, ),
            R1=('10k', R0402, {'LCSC Part': 'C201'}),
            R2=('22k', R0402, {'LCSC': 'C201'}),                        # 10k
            R3=('10k', R0402, {'LCSC': 'C999'}),
            U1=('INVGATE1', 'Package_TO_SOT_SMD:SOT-353_SC-70-5', {'MPN': 'INVGATE1DBVR'}),
            MK1=('INVMIC9', 'x:INVMIC9', {'LCSC': 'C401'}),
            TP1=('TestPoint', 'TestPoint:TestPoint_Pad_D1.0mm'))
        d['parts']['C5']['dnp'] = True
        d['parts']['C3']['board'] = {'LCSC': 'C101'}                    # schematic and board differ
        path = os.path.join(self.dir.name, 'design.json')
        with open(path, 'w') as f:
            json.dump(d, f)
        out = self.kb('check', '--design', path, '--boards', '5')
        sections = {block.split(':')[0].split()[0]: block for block in out.split('\n\n')}    # by their first word
        self.assertIn('not a capacitor', sections['WRONG'])
        self.assertIn('rated volts of C101', sections['WRONG'])
        self.assertIn('is 10kΩ, the design says 22kΩ', sections['WRONG'])
        self.assertIn('does not go on this footprint: part is SOT-23-5', sections['WRONG'])
        self.assertIn('C999', sections['LOOK'])
        self.assertIn('C102 in the schematic, C101 on the board', sections['LOOK'])
        self.assertIn('5 needed, 3 in stock', sections['SHORT'])
        self.assertIn('take C101', sections['NO'])
        self.assertIn('R1  10k', sections['FITS'])
        self.assertIn('not populated', out)
        self.assertIn('test points', out)

    def run_check(self, d):
        path = os.path.join(self.dir.name, 'volts.json')
        with open(path, 'w') as f:
            json.dump(d, f)
        out = self.kb('check', '--design', path, '--boards', '5')
        return out, {block.split(':')[0].split()[0]: block for block in out.split('\n\n')}

    def test_net_volts(self):
        number = {'LCSC': 'C101'}    # 16 V
        d = design(
            C1=('100nF', C0402, number), C2=('100nF', C0402, {'LCSC': 'C103'}), C3=('100nF', C0402, number), C4=('100nF', C0402, number),
            C5=('100nF', C0402, number), C6=('100nF', C0402, number),
            R1=('0', R0402, {'LCSC': 'C999'}),
            D1=('SMBJ24A', 'Diode_SMD:D_SMB', {'MPN': 'SMBJ24A'}),
            F2=('Fuse', 'x:PCB_fuse'))
        for ref, nets in (('C1', ['+24V', 'GND']), ('C2', ['+5V', 'GND']), ('C3', ['+3V3', 'GND']), ('C4', ['Net-(U1-IN)', 'GND']),
                          ('C5', ['/SYS', 'GND']), ('C6', ['/IN', 'GND']), ('R1', ['+24V', 'Net-(U1-IN)']), ('D1', ['/IN', 'GND'])):
            d['parts'][ref]['nets'] = nets
        out, sections = self.run_check(d)
        self.assertIn('rated 16 V, and +24V is 24 V', sections['WRONG'])
        self.assertIn('C1 C4', sections['WRONG'])    # through the 0 ohm link
        self.assertIn('under 1.3 times', sections['LOOK'])    # 6.3 V on 5 V
        self.assertIn('stands off 24 V', sections['LOOK'])
        self.assertIn(' v C5  ', sections['FITS'])
        self.assertIn('16 V on SYS: C5', sections['VOLTS'].replace('\n  ', ' '))
        self.assertIn('  C3  100nF', sections['FITS'])
        self.assertIn('exclude it from the BOM?', sections['NO'])

    def test_told_volts(self):
        d = design(C1=('100nF', C0402, {'LCSC': 'C101'}))
        d['parts']['C1']['nets'] = ['/a/VMIC', 'GND']
        path = os.path.join(self.dir.name, 'told.json')
        with open(path, 'w') as f:
            json.dump(d, f)
        self.assertIn('VOLTS NOT KNOWN', self.kb('check', '--design', path))
        self.assertIn('rated 16 V, and VMIC is 24 V', self.kb('check', '--design', path, '--volts', 'VMIC=24'))
        self.assertNotIn('VOLTS NOT KNOWN', self.kb('check', '--design', path, '--volts', '/a/VMIC=3V3'))
        self.assertIn('no net VMIX', self.kb('check', '--design', path, '--volts', 'VMIX=3'))
        self.assertIn('no net B', self.kb('check', '--design', path, '--volts', 'VMIC=3.3', 'B=1.8'))
        self.assertIn('rated 16 V, and VMIC is 24 V', self.kb('check', '--design', path, '--volts', 'GND=0', '--volts', 'VMIC=24'))

    def test_asked_live_and_money(self):
        """`check` with a part page of our own making: the real one is never asked here."""
        cache = self.env['KICAD_PARTS_CACHE']
        data.SOURCE, data.CACHE, data.INDEX = self.env['KICAD_PARTS_DB'], cache, os.path.join(cache, 'index.sqlite3')
        d = design(C9=('1uF', C0402, {'LCSC': 'C105'}),     # 1 in stock by the snapshot
                   U1=('INVMIC9', 'x:INVMIC9', {'LCSC': 'C401'}),    # 3 in stock
                   U2=('X', 'Package_TO_SOT_SMD:SOT-23-5', {'LCSC': 'C999'}),    # not in the snapshot
                   R1=('10k', R0402))
        asked = []

        def ask(numbers):
            asked.extend(numbers)
            for n in numbers:
                if n == 401:
                    yield n, None, 'not answered'
                    return
                yield n, {'stock': {105: 7000, 999: 2}[n], 'kind': 'extended', 'mfr': 'INV999', 'package': 'SOT-23-5', 'described': 'a thing',
                          'price': '1-9:2,10-:1' if n == 999 else ''}, None
        out, told = check.check(data.Parts(), d, 5, ask=ask)
        out = '\n'.join(out)
        self.assertEqual(asked, [999, 105, 401])    # those the snapshot lacks, then the shortest
        self.assertEqual((told['C9'][0], told['U2'][0], told['U1'][0]), ('fits', 'short', 'short'))
        self.assertIn('enough today: 7000 for 5', out)
        self.assertIn('not in the snapshot; its page today: short, 5 needed, 2 in stock', out)
        self.assertIn('short by a figure', out)
        self.assertIn('without an answer: C401', out)
        self.assertIn('The page gave no price for C105', out)
        self.assertIn('$3.51 for one board, $17.55 for 5', out)    # C999 at its page's price of 2 for 1 and for 5
        self.assertIn('from the part page: C999', out)
        self.assertIn('Not in the sum, 1 part ', out)
        asked.clear()
        few = '\n'.join(check.check(data.Parts(), d, 5, ask=ask, most=1)[0])
        self.assertEqual(asked, [999])
        self.assertIn('NOT ASKED', few)
        self.assertNotIn('NOT ASKED', out)
        # one with enough by the snapshot, none today; and the number to buy goes before another choice, whatever its digits
        asked.clear()
        none = lambda numbers: asked.extend(numbers) or [(n, {'stock': 0, 'kind': 'extended', 'mfr': 'X', 'package': 'X', 'described': '', 'price': ''}, None) for n in numbers[:1]]
        out, told = check.check(data.Parts(), design(R1=('10k', R0402, {'LCSC': 'C201', 'LCSC_alt': 'C105'}), C9=('100nF', C0402, {'LCSC': 'C101'})), 5, ask=none)
        out = '\n'.join(out)
        self.assertEqual(sorted(asked), [101, 201])
        ref = 'R1' if asked[0] == 201 else 'C9'
        self.assertEqual(told[ref][0], 'short')
        self.assertIn('short today: 5 needed, 0 in stock', out)
        self.assertIn(f'C{asked[1]}', out.split('NOT ASKED')[1])
        self.assertNotIn(f'take C{asked[0]}', out)
        two = design(U2=('X', 'Package_TO_SOT_SMD:SOT-23-5', {'LCSC': 'C999'}), U3=('Y', 'Package_TO_SOT_SMD:SOT-23-5', {'LCSC': 'C999'}))
        out = '\n'.join(check.check(data.Parts(), two, 5, ask=lambda numbers: ask([999]))[0])
        self.assertEqual(out.count('a thing'), 1)
        self.assertIn('the part as said at U2', out)
        out = '\n'.join(check.check(data.Parts(), design(U1=('INVMIC9', 'x:INVMIC9', {'LCSC': 'C401'})), 1)[0])
        self.assertIn('Takes more than a tenth of the stock: C401 1 of 3', out)

    def test_cost(self):
        steps = [(601, '1-9:1,10-99:0.5,100-:0.2'), (602, '1-:0.25'), (603, None)]
        db = sqlite3.connect(self.env['KICAD_PARTS_DB'])
        db.executemany(f'insert into jlc_components values({",".join("?" * len(COLUMNS))})',
                       [(*part(n, 'Logic Gates', f'INVSTEP{n}', 'SOT-23-5', {}, stock=60)[:12], steps_of, '{}') for n, steps_of in steps])
        db.commit()
        db.close()
        sot = 'Package_TO_SOT_SMD:SOT-23-5'
        d = design(U1=('INVSTEP601', sot, {'LCSC': 'C601'}), U2=('ANOTHER', sot, {'LCSC': 'C601'}),    # two lines, one number
                   U3=('INVSTEP602', sot, {'LCSC': 'C602'}), U4=('INVSTEP603', sot, {'LCSC': 'C603'}), U5=('X', sot, {'LCSC': 'C999'}),
                   R1=('10k', R0402), R2=('10k', R0402), R3=('10k', R0402))
        d['parts']['R3']['dnp'] = True
        path = os.path.join(self.dir.name, 'cost.json')
        with open(path, 'w') as f:
            json.dump(d, f)
        out = self.kb('cost', '--design', path, '--boards', '50', '4', '5', '49')
        rows = {line.split()[2]: line.split() for line in out.splitlines() if ' x C' in line}
        self.assertEqual(rows['C601'][:7], ['2', 'x', 'C601', '2.0000', '1.0000', '1.0000', '0.4000'])    # 8, 10, 98 and 100 pieces: at the borders
        self.assertEqual([line.split()[2] for line in out.splitlines() if ' x C' in line], ['C601', 'C602'])    # the dearest first
        self.assertIn('one board      2.25      1.25      1.25      0.65', out)
        self.assertIn('all boards      9.00      6.25     61.25     32.50', out)
        self.assertIn('4 PARTS WITHOUT ONE', out)
        self.assertIn('number not in the snapshot: U5 (C999, X)', out)
        self.assertIn('no price in the snapshot: U4 (C603, INVSTEP603)', out)
        self.assertIn('no order number: R1 R2 (10k)', out)
        self.assertIn('C601 INVSTEP601: 60 in stock, 98 needed for 49 boards', out)
        self.assertNotIn('C602 INVSTEP602: 60', out)
        self.assertIn('1 not populated', out)
        self.assertIn('numbers from 1', self.kb('cost', '--design', path, '--boards', '0'))

    def test_short_and_all_refs(self):
        d = design(**{f'R{n}': ('10k', R0402, {'LCSC': 'C201'}) for n in range(1, 41)})
        d['parts']['U1'] = design(U1=('INVMIC9', 'x:INVMIC9', {'LCSC': 'C401'}))['parts']['U1']
        d['parts'].update(design(C9=('1uF', C0402, {'LCSC': 'C105'}))['parts'])
        out, sections = self.run_check(d)
        self.assertNotIn('+3', out.split('BASIC')[0])
        self.assertIn('R40', sections['FITS'])
        self.assertIn('no substitute by the data', sections['SHORT'])
        self.assertIn('instead take C106', sections['SHORT'])


if __name__ == '__main__':
    unittest.main()
