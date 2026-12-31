#!/usr/bin/env python3
"""skills/kicad-review: what its script decides, against cases with known answers.

    skills/kicad/.venv/bin/python agent-loop/test_review.py [--demo [NAME...]]

Without KiCad, 2 s: values, part numbers and volts read from text; every check on a small design with the fault and on the same without it (a
check must be right or silent); `kr pins` on made-up pin tables. --demo: `kr read` on copies of KiCad's demos in a KiCad without a window,
its pins and nets against the netlist that kicad-cli writes, an unsaved edit that it must see, and what the checks say of these demos: they are no
test boards, so each fault told there was looked at by hand (FOUND). A new one is either true and goes in the list, or a false alarm.
--joins N FILE.json...: how well nets that are joined by mistake are found, on designs that --keep left (or `kr read --json`): what is told of two nets in one as the
design is (noise, or a find), then how often a line names the net when two are joined, N times at random, N times two that meet at a part. --misses shows those not found.
"""
import argparse
import collections
import copy
import glob
import importlib.util
import json
import math
import contextlib
import io
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMOS = os.environ.get('KICAD_DEMOS', f'{ROOT}/kicad/demos')
sys.path.insert(0, f'{ROOT}/skills/kicad-review/scripts')


def alone(name):
    """A module of the kicad skill that needs no KiCad, unlike its package"""
    spec = importlib.util.spec_from_file_location(name, f'{ROOT}/skills/kicad/scripts/kicad_agent/{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


along, mating, plugs = map(alone, ('along', 'mating', 'plugs'))
from kicad_review import checks, design, geometry, notes, pins, words  # noqa: E402

failed = []


def check(name, ok, detail=''):
    if not ok:
        failed.append(name)
    print(f'{"ok  " if ok else "FAIL"} {name}{": " + str(detail) if detail and not ok else ""}')


# ---- reading text ----

def reading():
    for text, want in (('5K1', 5100), ('5.1k 1%', 5100), ('100R', 100), ('470', 470), ('0R05', 0.05), ('10mΩ', 0.01), ('24,9k', 24900), ('27R4', 27.4), ('R0402_10K_1%_0.0625W_100PPM', 1e4),
                       ('R_0R_0402', 0), ('100kR', 1e5), ('10m / 1W', None), ('R', None), ('0402', None), ('DNP', None), ('NTC 10k B3950', 10000)):
        got = design.ohms(text)
        check(f'ohms {text!r}', got == want or want and got and abs(got / want - 1) < 1e-9, got)
    for text, want in (('0.1uF', 1e-7), ('100n', 1e-7), ('4u7', 4.7e-6), ('22pF_NM', 22e-12), ('2.2uF 4V', 2.2e-6), ('CC0402_100NF_16V_10%_X7R', 1e-7), ('10µF', 1e-5), ('100', None)):
        got = design.farads(text)
        check(f'farads {text!r}', got == want or want and got and abs(got / want - 1) < 1e-9, got)
    for text, want in (('22uF/25V', 25), ('2.2uF 4V', 4), ('10u 6.3V', 6.3), ('10u 6V3', 6.3), ('100n', None), ('5V to 12V', None)):
        check(f'rating {text!r}', design.rating(text) == want, design.rating(text))
    for name, want in (('+3V3', 3.3), ('P12V', 12), ('+3,3V_OUT', 3.3), ('/PWR_3,3-5V', None), ('5V_{AON}_EN', None), ('-12V', -12), ('/DCDC/12V_VDD', None), ('VCC_1.8V', 1.8), ('5VPG', None),
                       ('VBUS_USB2.0', None), ('12V_SENSE', None), ('+5V{slash}+3V3', None), ('Net-(U1-5V)', None), ('LED_5V', None), ('+5VBAT', 5), ('nRF52_VDD', None)):
        check(f'volts {name!r}', design.volts_in(name) == want, design.volts_in(name))
    for number, want in (('RC0402FR-0724K9L', ('R', 24900, None, '0402')), ('0402WGF2492TCE', ('R', 24900, None, '0402')), ('0603WAF510JT5E', ('R', 51, None, '0603')), ('0402WGJ0103TCE', ('R', 10000, None, '0402')),
                         ('CRCW06034K70FKEA', ('R', 4700, None, '0603')), ('ERJ-2RKF1002X', ('R', 10000, None, None)), ('RMCF0603FT10K0', ('R', 10000, None, '0603')),
                         ('CL05B104KO5NNNC', ('C', 1e-7, 16, '0402')), ('GRM188R61C106KAALD', ('C', 1e-5, 16, '0603')), ('CC0402KRX7R9BB104', ('C', 1e-7, 50, '0402')), ('C1005X6S1A105K050BC', ('C', 1e-6, 10, '0402')),
                         ('C0603C104K5RACTU', ('C', 1e-7, 50, '0603')), ('06033C104KAT2A', ('C', 1e-7, 25, '0603')), ('0402B104K160CT', ('C', 1e-7, 16, '0402'))):
        got = [f[:4] for f in design.from_part_number(number)]
        check(f'part number {number}', len(got) == 1 and got[0][0] == want[0] and abs(got[0][1] / want[1] - 1) < 1e-9 and got[0][2:] == want[2:], got)
    for number in ('CD4051BE', 'RC4558D', 'CL-GD5429', 'C0G', 'AT24CM02-SSHD-B', 'SMBJ24A', 'CR2032', '0402', 'C1525', 'GRM', 'RT9013-33GB'):
        check(f'no value in {number}', design.from_part_number(number) == [], design.from_part_number(number))


# ---- the checks, on designs of a few parts ----

def made(*parts, board=None, said=None):
    """A Design of 'REF VALUE | NUMBER[:NAME[:TYPE]]=NET ... | key=value ...'. NET '-': open; 'x': open and marked."""
    data = {'project': '/t/t', 'documents': ['schematic'], 'sheets': [{'path': '/', 'name': 't', 'page': '1', 'texts': []}], 'parts': {}}
    for text in parts:
        head, pin_text, *rest = [t.strip() for t in text.split('|')]
        ref, _, value = head.partition(' ')
        extra = dict(i.split('=', 1) for i in rest[0].split()) if rest else {}
        found = []
        for w in pin_text.split():
            pin, net = w.split('=', 1)
            num, name, kind = (pin.split(':') + ['', ''])[:3]
            found.append({'num': num, 'name': name, 'type': kind or 'passive', 'net': None if net in '-x' else net, 'nc': net == 'x'})
        data['parts'][ref] = {'value': value, 'lib': extra.pop('lib', 'T:' + ref.rstrip('0123456789')), 'footprint': extra.pop('fp', 'T:fp'), 'sheet': '/', 'dnp': bool(extra.pop('dnp', '')), 'no_bom': False,
                              'variants': [], 'datasheet': extra.pop('ds', ''), 'description': '', 'fields': extra, 'units': 1, 'pins': found}
    if board:
        data['board'] = {'outline': [0, 0, 50, 50], 'copper': [{'layer': 'F.Cu', 't': 0.035}, {'layer': 'B.Cu', 't': 0.035}], 'thickness': 1.6, 'classes': {}, 'sizes': {'Default': {'track': 0.2, 'clearance': 0.2}},
                         'footprints': {}, 'tracks': {}, 'vias': {}, 'zones': {}} | board
        plain = {'middles': {}, 'mount': '', 'dnp': False, 'no_bom': False, 'no_pos': False}
        data['board']['footprints'] = {ref: plain | f for ref, f in data['board']['footprints'].items()}
    return design.Design(data, said)


def told(d, name=None, level=None):
    return [(l, n, tuple(w), t) for l, n, w, t in checks.run(d) if l != 'number' and name in (None, n) and level in (None, l)]


CHIP = 'U1 X | 1:VCC:power_input=+3V3 2:GND:power_input=GND 3:SDA:bidirectional=/SDA 4:SCL:input=/SCL', 'C1 100n | 1=+3V3 2=GND'
BUS = 'U2 Y | 1:VCC:power_input=+3V3 2:GND:power_input=GND 3:SDA:bidirectional=/SDA 4:SCL:input=/SCL',
UP = 'R1 4k7 | 1=+3V3 2=/SDA', 'R2 4k7 | 1=+3V3 2=/SCL'
SOCKET = lambda n, tvs=True, **k: [f'J{n} USB | 1:VBUS=+5V 2:D-=/U{n}D- 3:D+=/U{n}D+ 4:GND=GND | lib=C:USB_A'] + [f'D{n}{i} TVS | 1:A1=GND 2:A2=/U{n}D{s} | lib=C:TVS' for i, s in enumerate('-+') if tvs or s == '+']
HUB = 'U9 HUB | ' + ' '.join(f'{2 * n + i}:USB{n}D{s}:bidirectional=/U{n}D{s}' for n in range(1, 6) for i, s in enumerate('-+'))

# name: (check, level, the design with the fault, the same without it)
CASES = {
    'value against part number': ('value', 'fault', ['R1 51K | 1=/a 2=GND | MPN=0402WGF5101TCE'], ['R1 5.1K | 1=/a 2=GND | MPN=0402WGF5101TCE']),
    'value against what the order number buys': ('value', 'fault', ['C1 0.1uF | 1=/a 2=GND | LCSC=C106200 ds=https://x/_100pF-101-5-50V_C106200.html'], ['C1 100pF | 1=/a 2=GND | LCSC=C106200 ds=https://x/_100pF-101-5-50V_C106200.html']),
    'link of another part': ('value', 'odd', ['C1 22uF | 1=/a 2=GND | LCSC=C6119813 ds=https://x/CL05A105KP5NNNC_C14445.html'], ['C1 1uF | 1=/a 2=GND | LCSC=C6119813 ds=https://x/CL05A105KP5NNNC_C14445.html']),
    'size against footprint': ('size', 'fault', ['R1 10k | 1=/a 2=GND | MPN=RC0603FR-0710KL fp=R:R_0402_1005Metric'], ['R1 10k | 1=/a 2=GND | MPN=RC0402FR-0710KL fp=R:R_0402_1005Metric']),
    'capacitor under the volts': ('rating', 'fault', ['C1 10uF/10V | 1=+12V 2=GND'], ['C1 10uF/25V | 1=+12V 2=GND']),
    'capacitor on volts nobody knows': ('rating', 'fault', None, ['C1 10uF/10V | 1=VPP 2=GND']),
    'capacitor on volts the person said': ('rating', 'fault', (['C1 10uF/10V | 1=VPP 2=GND'], {'supplies': {'VPP': {'volts': 13}}}), (['C1 10uF/16V | 1=VPP 2=GND'], {'supplies': {'VPP': {'volts': 12}}})),
    'capacitor under a lithium cell': ('rating', 'odd', ['C1 2.2uF 4V | 1=+BATT 2=GND'], ['C1 2.2uF 6.3V | 1=+BATT 2=GND']),
    'LED the wrong way round': ('reversed', 'fault', ['D1 red | 1:K=/n 2:A=GND | lib=Device:LED', 'R1 1k | 1=+5V 2=/n'], ['D1 red | 1:K=GND 2:A=/n | lib=Device:LED', 'R1 1k | 1=+5V 2=/n']),
    'LED to a minus supply': ('reversed', 'fault', None, ['D1 red | 1:K=/n 2:A=GND | lib=Device:LED', 'R1 1k | 1=-12V 2=/n']),
    'diode across a supply': ('reversed', 'fault', ['D1 1N5819 | 1:K=GND 2:A=+5V'], ['D1 SMAJ5.0A | 1:K=+5V 2:A=GND']),
    'electrolytic the wrong way round': ('reversed', 'fault', ['C1 100uF | 1:+=GND 2:-=+12V'], ['C1 100uF | 1:+=+12V 2:-=GND']),
    # KiCad's own symbols of polarised capacitors have no pin names: pin 1 is the plus
    'KiCad\'s C_Polarized, plus on ground': ('reversed', 'fault', ['C1 100uF | 1=GND 2=+5V | lib=Device:C_Polarized'], ['C1 100uF | 1=+5V 2=GND | lib=Device:C_Polarized']),
    'C_Polarized_Small_US on VBUS': ('reversed', 'fault', ['C1 100uF | 1=GND 2=VBUS_USB | lib=mine:C_Polarized_Small_US'], ['C1 100uF | 1=VBUS_USB 2=GND | lib=mine:C_Polarized_Small_US']),
    'CP behind a diode at a regulator': ('reversed', 'fault', ['C1 220uF | 1=GND 2=Net-(D1-K) | lib=mine:CP', 'U1 7805 | 1:VI:input=Net-(D1-K) 2:GND=GND 3:VO=VCC'],
                                         ['C1 220uF | 1=Net-(D1-K) 2=GND | lib=mine:CP', 'U1 7805 | 1:VI:input=Net-(D1-K) 2:GND=GND 3:VO=VCC']),
    'CP between two supplies': ('reversed', 'fault', ['C1 10uF | 1=+5V 2=+12V | lib=Device:CP'], ['C1 10uF | 1=+12V 2=+5V | lib=Device:CP']),
    'CP on a net nobody knows': ('reversed', 'odd', ['C1 10uF | 1=GND 2=/x | lib=Device:CP'], ['C1 10uF | 1=/x 2=GND | lib=Device:CP']),
    'CP to a minus supply': ('reversed', None, None, ['C1 10uF | 1=GND 2=-12V | lib=Device:CP', 'C2 10uF | 1=GND 2=VEE | lib=Device:CP', 'C3 10uF | 1=GND 2=/x | lib=Device:CP', 'U1 OPA | 4:V-:power_input=/x']),
    'an unpolarised one': ('reversed', None, None, ['C1 10uF | 1=GND 2=+12V | lib=Device:C']),
    'ground pin on a supply': ('supply', 'fault', ['J1 IN | 1:VBUS=GND 2:GND=+5V'], ['J1 IN | 1:VBUS=+5V 2:GND=GND']),
    'data on clock': ('crossed', 'fault', ['U1 X | 1:SDA:bidirectional=/a 2:SCL:input=/b', 'U2 Y | 1:SCL:input=/a 2:SDA:bidirectional=/b'], ['U1 X | 1:SDA:bidirectional=/a 2:SCL:input=/b', 'U2 Y | 2:SCL:input=/b 1:SDA:bidirectional=/a']),
    'D+ on D-': ('crossed', 'fault', ['U1 X | 1:D+=/a 2:D-=/b', 'J1 Y | 1:D-=/a 2:D+=/b'], ['U1 X | 1:D+=/a 2:D-=/b', 'J1 Y | 1:D+=/a 2:D-=/b']),
    'one part joins its own pins': ('crossed', 'fault', None, ['J1 USB_C | A6:D+=/a B6:D+=/a A7:D-=/a']),
    'a pin of several uses': ('crossed', 'fault', None, ['U1 X | 1:SDA/MOSI/PA1=/a', 'U2 Y | 1:SCL:input=/a']),
    'one pull-up of two': ('pullup', 'fault', [*CHIP, *BUS, UP[1]], [*CHIP, *BUS, *UP]),
    'pull-up behind a series resistor': ('pullup', None, None, [CHIP[0].replace('=/SDA', '=/SDA_1'), CHIP[1], *BUS, *UP, 'R3 33R | 1=/SDA 2=/SDA_1']),
    'no pull-ups at all': ('pullup', 'odd', [*CHIP, *BUS], [*CHIP, *BUS, *UP]),
    'a pull-up that is not fitted': ('pullup', 'fault', [*CHIP, *BUS, UP[1], UP[0] + ' | dnp=1'], [*CHIP, *BUS, *UP]),
    'CC resistor': ('cc', 'fault', ['J1 USB_C | A5:CC1=/c1 B5:CC2=/c2', 'R1 5.1k | 1=/c1 2=GND', 'R2 51k | 1=/c2 2=GND'], ['J1 USB_C | A5:CC1=/c1 B5:CC2=/c2', 'R1 5.1k | 1=/c1 2=GND', 'R2 5k1 | 1=/c2 2=GND']),
    'CC joined': ('cc', 'fault', ['J1 USB_C | A5:CC1=/c 1:CC2=/c', 'R1 5.1k | 1=/c 2=GND'], None),
    'CC with nothing': ('cc', 'odd', ['J1 USB_C | A5:CC1=x B5:CC2=x'], ['J1 USB_C | A5:CC1=/c1 B5:CC2=/c2', 'U1 PD | 1:CC1=/c1 2:CC2=/c2']),
    'crystal with two values': ('crystal', 'fault', ['Y1 12MHz | 1=/xi 2=/xo', 'C1 12pF | 1=/xi 2=GND', 'C2 47pF | 1=/xo 2=GND'], ['Y1 12MHz | 1=/xi 2=/xo', 'C1 12pF | 1=/xi 2=GND', 'C2 12pF | 1=/xo 2=GND']),
    'crystal with one capacitor': ('crystal', 'fault', ['Y1 12MHz | 1=/xi 2=/xo', 'C1 12pF | 1=/xi 2=GND'], ['Y1 12MHz | 1=/xi 2=/xo']),
    'LED resistor far too small': ('led', 'fault', ['D1 red | 1:K=GND 2:A=/n | lib=Device:LED', 'R1 4R7 | 1=+5V 2=/n'], ['D1 red | 1:K=GND 2:A=/n | lib=Device:LED', 'R1 470 | 1=+5V 2=/n']),
    'LED resistor, volts not known': ('led', 'odd', ['D1 red | 1:K=/n 2:A=/io | lib=Device:LED', 'R1 4R7 | 1=GND 2=/n'], ['D1 red | 1:K=/n 2:A=/io | lib=Device:LED', 'R1 330 | 1=GND 2=/n']),
    'one of five without its TVS': ('sibling', 'odd', [HUB, *(p for n in range(1, 6) for p in SOCKET(n, n != 3))], [HUB, *(p for n in range(1, 6) for p in SOCKET(n))]),
    'one series resistor of another value': ('sibling', 'odd', [f'D{n} red | 1:K=GND 2:A=/n{n} | lib=Device:LED' for n in range(1, 6)] + [f'R{n} {"47k" if n == 2 else "470"} | 1=/n{n} 2=/io{n}' for n in range(1, 6)],
                                             [f'D{n} red | 1:K=GND 2:A=/n{n} | lib=Device:LED' for n in range(1, 6)] + [f'R{n} 470 | 1=/n{n} 2=/io{n}' for n in range(1, 6)]),
    'supply without a capacitor': ('bare', 'odd', ['U1 X | 1:VDD:power_input=+3V3 2:GND=GND', 'U2 REG | 1:OUT:power_output=+3V3'], ['U1 X | 1:VDD:power_input=+3V3 2:GND=GND', 'U2 REG | 1:OUT:power_output=+3V3', 'C1 1u | 1=+3V3 2=GND']),
    'a supply after a chip\'s number': ('unfed', 'odd', ['U1 X | 1:V_{CCA}:power_input=nRF52_VDD 2:GND=GND', 'C1 1u | 1=nRF52_VDD 2=GND'], ['U1 X | 1:V_{CCA}:power_input=nRF52_VDD 2:GND=GND', 'C1 1u | 1=nRF52_VDD 2=GND', 'U2 REG | 1:OUT:power_output=nRF52_VDD']),
    'supply that nothing feeds': ('unfed', 'odd', ['U1 X | 1:VDD:power_input=+3V3 2:GND=GND', 'C1 1u | 1=+3V3 2=GND'], ['U1 X | 1:VDD:power_input=+3V3 2:GND=GND', 'C1 1u | 1=+3V3 2=GND', 'L1 2u2 | 1=/sw 2=+3V3']),
    'enable held by nothing': ('held', 'odd', ['U1 REG | 1:EN:input=/en 2:VIN:power_input=+5V', 'TP1 t | 1=/en'], ['U1 REG | 1:EN:input=/en 2:VIN:power_input=+5V', 'R1 100k | 1=/en 2=GND']),
    'soft start is no enable': ('held', 'odd', None, ['U1 REG | 1:SS:input=/ss 2:VIN:power_input=+5V', 'C1 10n | 1=/ss 2=GND']),
    'gate that floats in reset': ('held', 'odd', ['Q1 FET | 1:G=/g 2:S=GND 3:D=/d', 'U1 MCU | 1:PA1:bidirectional=/g'], ['Q1 FET | 1:G=/g 2:S=GND 3:D=/d', 'U1 MCU | 1:PA1:bidirectional=/g', 'R1 100k | 1=/g 2=GND']),
    'a signal named after its level is no supply': ('reversed', 'fault', None, ['D1 red | 1:K=/LED_ON_3V3 2:A=+3V3 | lib=Device:LED', 'U1 MCU | 1:PA1:bidirectional=/LED_ON_3V3']),
    'both ends of a part on one net': ('two_in_one', 'odd', ['R1 10k | 1=/a 2=/a', 'U1 X | 1::input=/a'], ['R1 10k | 1=/a 2=/b', 'U1 X | 1::input=/a']),
    'a connector or test point with both pins on one net': ('two_in_one', None, None, ['J1 GND | 1=GND 2=GND | lib=C:Conn', 'TP1 t | 1=GND 2=GND']),
    'a resistor of a pack': ('two_in_one', 'odd', ['RN1 4x33 | 1:R1.1=/a 8:R1.2=/a 2:R2.1=/c 7:R2.2=/d'], ['RN1 4x33 | 1:R1.1=/a 8:R1.2=/b 2:R2.1=/a 7:R2.2=/d']),
    'drain on source': ('two_in_one', 'odd', ['Q1 FET | 1:G=/g 2:S=/a 3:D=/a'], ['Q1 FET | 1:G=/a 2:S=GND 3:D=/a']),  # gate on drain is a circuit
    'a regulator\'s input on its output': ('two_in_one', 'odd', ['U1 LDO | 1:IN:power_input=+5V 2:GND=GND 3:OUT:power_output=+5V'], ['U1 LDO | 1:IN:power_input=+5V 2:GND=GND 3:OUT:power_output=+3V3 4:OUT:passive=+3V3']),
    'two I/O pins of a chip': ('two_in_one', 'odd', ['U1 MCU | 1:PA1:bidirectional=/a 2:PB3:bidirectional=/a', 'U2 X | 1:A:input=/a'], ['U1 MCU | 1:PA1:bidirectional=/a 2:PB3:bidirectional=/b', 'U2 X | 1:A:input=/a 2:B:input=/a']),
    'both rows of a USB-C socket, outputs side by side': ('two_in_one', None, None, ['J1 USB_C | A6:DP1:bidirectional=/a B6:DP2:bidirectional=/a', 'U1 DRV | 1:OUT1:output=/m 2:OUT2:output=/m', 'M1 x | 1=/m 2=GND']),
    'the only line with two pins of a chip': ('two_in_one', 'odd', ['U1 FPGA | ' + ' '.join(f'{n}:P{n}=/n{n}' for n in range(1, 11)) + ' 11:P11=/n3'], ['U1 FPGA | ' + ' '.join(f'{n}:P{n}=/n{n}' for n in range(1, 11)) + ' 11:P11=/n3 12:P12=/n4']),
    'enables of one chip together': ('two_in_one', None, None, ['U1 PMIC | ' + ' '.join(f'{n}:P{n}=/n{n}' for n in range(1, 11)) + ' 11:EN_A:input=/en 12:EN_B:input=/en']),
    'feedback with another chip': ('two_in_one', 'odd', ['U1 BUCK | 1:FB:input=/x 2:SW:output=/sw', 'U2 MCU | 1:PA1:bidirectional=/x'], ['U1 BUCK | 1:FB:input=/x 2:SW:output=/sw', 'U2 MCU | 1:PA1:bidirectional=/y', 'R1 10k | 1=/x 2=/y']),
    'an output on ground': ('two_in_one', 'odd', ['U1 X | 1:TXD:output=GND'], ['U1 X | 1:RXD:input=GND 2:CLK:input=GND', 'U2 BUF | 1:A1:bidirectional=GND 2:B1:bidirectional=GND']),
    'SDA on a supply': ('two_in_one', 'odd', ['U1 X | 1:SDA:open_collector=+3V3 2:VDD:power_input=+3V3', 'C1 1u | 1=+3V3 2=GND'], ['U1 X | 1:SDA:open_collector=/SDA 2:VDD:power_input=+3V3 3:EN:input=+3V3', 'C1 1u | 1=+3V3 2=GND']),
    'data of two buses': ('two_in_one', 'odd', ['U1 X | 1:SDA:bidirectional=/a', 'U2 Y | 1:MISO:output=/a'], ['U1 X | 1:SDA/MISO:bidirectional=/a', 'U2 Y | 1:MISO:output=/a', 'U3 Z | 1:PG:open_collector=/b', 'U4 Z | 1:EN:input=/b']),
    'two converters on one supply': ('two_in_one', 'odd', ['U1 BUCK | 1:SW:output=/s1', 'U2 BUCK | 1:SW:output=/s2', 'L1 1u | 1=/s1 2=+3V3', 'L2 1u | 1=/s2 2=+3V3'],
                                     ['U1 BUCK | 1:SW1:output=/s1 2:SW2:output=/s2', 'U2 BOOST | 1:SW:output=/s3 2:VIN:power_input=+3V3', 'L1 1u | 1=/s1 2=+3V3', 'L2 1u | 1=/s2 2=+3V3', 'L3 1u | 1=+3V3 2=/s3']),
    'something between an LED and its resistor': ('two_in_one', 'odd', ['D1 red | 1:K=GND 2:A=/n | lib=Device:LED', 'R1 470 | 1=+5V 2=/n', 'C1 1u | 1=/n 2=/x'], ['D1 red | 1:K=GND 2:A=/n | lib=Device:LED', 'R1 470 | 1=+5V 2=/n', 'C1 1u | 1=/m 2=/x']),
    'two chips at a crystal': ('two_in_one', 'odd', ['Y1 12MHz | 1=/xi 2=/xo', 'U1 X | 1:P1:input=/xi', 'U2 Y | 1:A:input=/xi'], ['Y1 12MHz | 1=/xi 2=/xo', 'U1 X | 1:P1:input=/xi', 'C1 12p | 1=/xi 2=GND']),
    'a pin named after other volts': ('supply', 'odd', ['J1 HDR | 1:3V3=+5V 2:GND=GND | lib=C:Conn'], ['J1 HDR | 1:3V3=+3V3 2:GND=GND 3:5V=+5V_USB | lib=C:Conn']),
    'TX on TX': ('uart', 'odd', ['U1 X | 1:TXD:output=/a 2:RXD:input=/b', 'U2 Y | 1:TXD:output=/a 2:RXD:input=/b'], ['U1 X | 1:TXD:output=/a 2:RXD:input=/b', 'U2 Y | 1:RXD:input=/a 2:TXD:output=/b']),
}


def cases():
    for name, (what, level, bad, good) in CASES.items():
        for design_of, wanted in ((bad, True), (good, False)):
            if design_of:
                parts, said = design_of if isinstance(design_of, tuple) else (design_of, None)
                got = told(made(*parts, said=said), what, level if wanted else None)
                check(f'{name}{"" if wanted else ", mended"}', bool(got) == wanted, got)


def pad(num, net, x, y, size=(1, 1)):
    return {'num': num, 'net': net, 'at': [x, y], 'size': list(size), 'pin': '', 'type': 1, 'hole': 0}


def on_board():
    """Those that need the board."""
    def diode(lib, first, bar):
        long = (-1, 2) if bar < 1.5 else (1, 4)  # the lines beside it reach to the marked end
        silk = [[[x, y] for x in long] for y in (-1, 1)] + [[[bar, -1], [bar, 1]]]
        parts = [f'D1 1N4148 | 1:{first}=/a 2:{"K" if first == "A" else "A"}=/b | fp={lib}']
        return made(*parts, board={'footprints': {'D1': {'lib': lib, 'value': '', 'at': [0, 0], 'angle': 0, 'side': 'front', 'pads': [pad('1', '/a', 0, 0), pad('2', '/b', 3, 0)], 'silk': silk, 'texts': []}}})
    check('anode at pad 1 of a KiCad footprint', told(diode('Diode_SMD:D_SOD-123', 'A', -1), 'polarity', 'fault'))
    check('cathode at pad 1 of it', not told(diode('Diode_SMD:D_SOD-123', 'K', -1), 'polarity'))
    check('a footprint of the project of that name, marked at pad 1', told(diode('mine:D_SOD-123', 'A', -1), 'polarity', 'fault'))
    check('the same, marked at pad 2: not told', not told(diode('mine:D_SOD-123', 'A', 4), 'polarity'))
    check('a footprint of another name: not told', not told(diode('mine:SOD123', 'A', -1), 'polarity'))
    # A SOT-23 whose pads are numbered by function, turned, and seen through the board
    spots = {'1': (-1, -0.95), '2': (-1, 0.95), '3': (1, 0)}
    for turned, side in ((0, 'front'), (90, 'front'), (200, 'front'), (0, 'back'), (270, 'back')):
        a = math.radians(turned)
        at = {n: ((x if side == 'front' else -x) * math.cos(a) + y * math.sin(a), y * math.cos(a) - (x if side == 'front' else -x) * math.sin(a)) for n, (x, y) in spots.items()}
        f = {'lib': 'mine:SOT23EBC', 'value': '', 'at': [0, 0], 'angle': turned, 'side': side, 'silk': [], 'texts': [], 'pads': [pad('2', 'b', *at['1']), pad('1', 'e', *at['2']), pad('3', 'c', *at['3'])]}
        d = made('Q1 3906 | 1:E=e 2:B=b 3:C=c', board={'footprints': {'Q1': f}})
        check(f'leads of a SOT-23 by place, {turned} degrees, {side}', d.places('Q1') == {'1': '2', '2': '1', '3': '3'}, d.places('Q1'))
    chip = 'U1 X | 1:VDD:power_input=+3V3 2:GND=GND', 'C1 100n | 1=+3V3 2=GND', 'L1 2u2 | 1=/sw 2=+3V3'
    feet = lambda x: {'U1': {'lib': 'a:b', 'value': '', 'at': [0, 0], 'angle': 0, 'side': 'front', 'pads': [pad('1', '+3V3', 0, 0), pad('2', 'GND', 1, 0)], 'silk': [], 'texts': []},
                      'C1': {'lib': 'a:c', 'value': '', 'at': [x, 0], 'angle': 0, 'side': 'front', 'pads': [pad('1', '+3V3', x, 0), pad('2', 'GND', x + 1, 0)], 'silk': [], 'texts': []}}
    check('capacitor far from its chip', told(made(*chip, board={'footprints': feet(20)}), 'far', 'odd'))
    check('capacitor beside its chip', not told(made(*chip, board={'footprints': feet(2)}), 'far'))
    near = told(made(*chip, 'U2 Y | 1:VCC:power_input=+3V3', board={'footprints': feet(8.5) | {'U2': {**feet(0)['U1'], 'pads': [pad('1', '+3V3', 10, 0)]}}}), 'far')
    check('the nearest capacitor is another chip\'s', near and 'U1.1' in near[0][3] and 'which stands at U2' in near[0][3] and 'U2.1' not in near[0][3], near)
    more = {'U1': {**feet(2)['U1'], 'pads': [pad('1', '+3V3', 0, 0), pad('2', 'GND', 1, 0), pad('3', '', 2, 0), pad('4', '', 3, 0)]}}
    lost = told(made(*chip, board={'footprints': feet(2) | more}), 'pads', 'odd')
    check('pads the symbol has no pins for', len(lost) == 1 and 'pads 3, 4' in lost[0][3], lost)
    more['U1']['pads'] = more['U1']['pads'][:2] + [pad('', '', 2, 0)]
    check('a hole without a number is no such pad', not told(made(*chip, board={'footprints': feet(2) | more}), 'pads'))
    check('vias without a drill', told(made(*chip, board={'vias': {'GND': {'1e-05': 9}}}), 'drill', 'fault'))
    check('ordinary vias', not told(made(*chip, board={'vias': {'GND': {'0.2': 9, '0.4': 2}}}), 'drill'))
    again = lambda n: made(*chip, board={'doubled': [['+3V3', 'F.Cu', [1, 1], [2, 1], n], ['GND', 'F.Cu', [1, 1], [2, 1], 2]]})
    got = told(again(64), 'doubled', 'odd')
    check('one track 64 times at a place', len(got) == 1 and '63 tracks too many' in got[0][3], got)
    check('a track twice, as good boards have', not told(again(2), 'doubled'))
    laid = {'tracks': {'+3V3': {'F.Cu': {'0.2': 40, '1': 5}}}, 'classes': {'+3V3': 'Default'}}
    amps = lambda a: made(*chip, board=laid, said={'supplies': {'+3V3': {'amps': a}}})
    check('track too narrow for what is said', told(amps(3), 'copper', 'odd'))
    check('track wide enough', not told(amps(0.3), 'copper'))
    thin = {'tracks': {'VIN': {'F.Cu': {'0.15': 5}}}, 'classes': {'VIN': 'Default'}}
    check('supply on a narrow track, amperes not said', told(made('J1 IN | 1=VIN 2=GND', board=thin), 'copper', 'odd'))
    behind = {'footprints': {'U1': {**feet(2)['U1'], 'pads': [pad('1', 'GND', 0, 0), pad('2', '+3V3', 1, 0)]}}}
    check('board with other nets', told(made(*chip, board=behind), 'behind', 'odd'))
    nc = made('U1 X | 1:VDD:power_input=+3V3 2:GND=GND 3:A=x', *chip[1:], board={'footprints': feet(2)})
    text = words.text(nc)['design.txt']
    check('dump: nearest capacitor with its distance', 'C1 100n>GND 2.0mm' in text, text)
    check('dump: no-connect told', 'marked no-connect: 3 A' in text, text)


def solder(num, net, x, y, size=(1, 1), copper=1.0, paste=None, **more):
    return {**pad(num, net, x, y, size), 'copper': copper, 'paste': copper if paste is None else paste, **more}


def making():
    """What is printed, placed and soldered."""
    all_told = lambda d, name, level=None: [i for i in checks.run(d) if i[1] == name and level in (None, i[0])]
    circle = [(math.cos(k * math.pi / 50), math.sin(k * math.pi / 50)) for k in range(101)]
    square = [(0, 0), (2, 0), (2, 1), (0, 1)]
    for name, shapes, margin, want in (('a square', [(square, None)], 0, 2), ('grown', [(square, None)], 0.1, 2.6 + math.pi * 0.01), ('shrunk', [(square, None)], -0.1, 1.44), ('shrunk to nothing', [(square, None)], -5, 0),
                                       ('a circle that is a line', [(circle, 0.2)], 0, math.pi * 0.4), ('a dot drawn as a circle', [([(x / 5, y / 5) for x, y in circle], 0.45)], 0, math.pi * 0.425 ** 2),
                                       ('two that overlap', [(square, None), ([(x + 1, y) for x, y in square], None)], 0, 3)):
        got = geometry.area(shapes, margin)
        check(f'area of {name}', abs(got - want) < 0.01, (got, want))
    check('distance to a circle from its middle', abs(geometry.distance([(circle, 0.2)], (0, 0)) - 0.9) < 0.01)
    c = along.Fill([(0, 0), (10, 0), (10, 10), (6, 10), (6, 2), (4, 2), (4, 10), (0, 10)])  # a U
    check('in a filled area and beside it', c.has((1, 5)) and c.has((9, 5)) and not c.has((5, 5)) and not c.has((11, 5)))
    check('a pad that only a spoke reaches', along.Fill([(0, 0), (3, 0), (3, 1), (0, 1)]).touches([(2, -1), (6, -1), (6, 3), (2, 3)]))

    def foot(ref='U1', lib='mine:QFN', at=(0, 0), middles=None, pads=(), **more):
        return {ref: {'lib': lib, 'value': '', 'at': list(at), 'angle': 0, 'side': 'front', 'silk': [], 'texts': [], 'middles': middles or {'body': [0, 0], 'pads': [0, 0]}, 'mount': 'smd',
                      'dnp': False, 'no_bom': False, 'no_pos': False, 'pads': list(pads), **more}}

    def design_of(feet, *parts, **board):
        return made(*(parts or [f'{ref} X | 1=/a 2=GND' for ref in feet]), board={'footprints': feet, **board})
    off = {'body': [0, -1.2], 'pads': [0, -1.3]}
    got = all_told(design_of(foot(middles=off) | foot('U2', middles=off)), 'origin', 'odd')
    check('origin off the middle, two alike in one line', len(got) == 1 and got[0][2] == ['U1', 'U2'] and '1.20 mm' in got[0][3], got)
    check('origin in the middle of the pads, not of the body', not all_told(design_of(foot(middles={'body': [0, -1.2], 'pads': [0, 0.1]})), 'origin'))
    for name, more in (('left out of the position file', {'no_pos': True}), ('through-hole', {'mount': 'th'}), ('not fitted', {'dnp': True}), ('a test point', {'lib': 'mine:TestPoint_2Pads'})):
        check(f'origin of a part {name}: not told', not all_told(design_of(foot(middles=off, **more)), 'origin'))
    check('origin of a connector: not told', not all_told(design_of(foot('J1', middles=off)), 'origin'))

    edge = [solder(str(n), '/a', 3 * math.cos(n), 3 * math.sin(n), copper=0.3) for n in range(1, 9)]
    qfn = lambda paste, **more: design_of(foot(pads=[*edge, solder('9', 'GND', 0, 0, (3, 3), 9.0, paste, **more)]))
    check('large pad with paste all over', all_told(qfn(9.0), 'paste', 'odd'))
    check('large pad with windows: a number to look up', [i[0] for i in all_told(qfn(5.4), 'paste')] == ['number'] and '60 %' in all_told(qfn(5.4), 'paste')[0][3], all_told(qfn(5.4), 'paste'))
    check('large pad without paste', 'gets no paste' in all_told(qfn(0), 'paste', 'odd')[0][3])
    split = design_of(foot(pads=[*edge, solder('9', 'GND', 0, 0, (3, 3), 9.0, 0), *(solder('9', 'GND', x, 0, copper=2.0) for x in (-1, 1))]))
    check('large pad that gets its paste through smaller ones', not all_told(split, 'paste', 'odd'), all_told(split, 'paste'))
    check('pads all alike', not all_told(design_of(foot(pads=edge)), 'paste'))

    row = lambda mm, cover: design_of(foot(pads=[solder('1', '/a', 0, 0, via=[mm, 0.5, 0, cover]), solder('2', 'GND', 2, 0)]))
    for mm, cover, says in ((-0.2, 'open', 'in_pads'), (-0.2, 'tented', 'in_pads'), (-0.2, 'filled', None), (0.1, 'open', 'beside_pads'), (0.12, 'tented', None), (0.05, 'tented', 'thin_mask'), (0.05, 'filled', None), (0.3, 'open', None)):
        got = all_told(row(mm, cover), 'wick')
        check(f'via {mm} mm from a pad\'s opening, {cover}', [i[2][0] for i in got] == ([says] if says else []), got)
    for name, more in (('by the board', {}), ('by the schematic', None)):
        feet = foot(middles=off, dnp=more is not None, pads=[*edge, solder('9', 'GND', 0, 0, (3, 3), 9.0, 0), solder('10', '/a', 1, 1, via=[-0.2, 0, 0, 'open'])])
        d = design_of(feet, 'U1 X | 1=/a 2=GND' + (' | dnp=1' if more is None else ''))
        check(f'not fitted {name}: no paste, via or origin line', not any(all_told(d, n) for n in ('paste', 'wick', 'origin')), checks.run(d))
    check('via under the heat pad of a small chip', not all_told(design_of(foot(pads=[*edge, solder('9', 'GND', 0, 0, (1.5, 1.5), 2.2, 1.3, via=[-1, 0, 0, 'tented'])])), 'wick', 'odd'))
    check('via under a large pad', not all_told(qfn(5.4, via=[-1, 0, 0, 'tented']), 'wick'))
    got = all_told(qfn(5.4, via=[0.1, 1, 0, 'tented']), 'wick')
    check('covered via close to a pad with its own share of paste: a number', [i[0] for i in got] == ['number'], got)

    regulator = 'U1 REG | 1:IN:power_input=VIN 2:GND:power_input=GND 3:OUT:power_output=/x', 'R1 0 | 1=/x 2=/load', 'U2 X | 1:VDD:power_input=/load 2:GND=GND', 'C1 1u | 1=/x 2=GND'
    both = {'GND': {'F.Cu': 90, 'In1.Cu': 95}}
    ground = lambda mm, zones: design_of(foot(pads=[solder('1', 'VIN', 0, 0), solder('2', 'GND', 1, 0, ground=mm), solder('3', '/x', 2, 0)]) |
                                         foot('C1', pads=[solder('1', '/x', 3, 0), solder('2', 'GND', 4, 0, ground=7.0)]), *regulator, zones=zones, outline=[0, 0, 10, 10])
    got = all_told(ground(8.0, both), 'return', 'odd')
    check('regulator far from the ground plane', len(got) == 1 and '8.0 mm (C1 7.0 mm)' in got[0][3], got)
    check('regulator without a way to it', 'none at all' in all_told(ground(-1, both), 'return', 'odd')[0][3])
    check('regulator with a via beside it', not all_told(ground(1.0, both), 'return'))
    check('no plane on another layer', not all_told(ground(8.0, {'GND': {'F.Cu': 90}}), 'return'))

    many = lambda pitch, fields=None, **more: design_of({k: v for n in range(1, 13) for k, v in foot(f'U{n}', pads=[solder(str(i), '/a', i * pitch, 0) for i in range(8)]).items()} | more,
                                                        *(f'U{n} X | 1=/a 2=GND' + (f' | MPN={fields(n)}' if fields and fields(n) else '') for n in range(1, 13)), *(f'{ref} X | 1=/a' for ref in more))
    check('fine parts, no marks to aim by', all_told(many(0.5), 'fiducials', 'odd'))
    check('fine parts and marks', not all_told(many(0.5, FID1=foot(lib='Fiducial:Fiducial_1mm')['U1']), 'fiducials'))
    check('coarse parts', not all_told(many(0.65), 'fiducials'))
    check('order numbers for all', not all_told(many(0.65, lambda n: f'AB{n}'), 'no_order'))
    got = all_told(many(0.65, lambda n: n != 3 and f'AB{n}'), 'no_order', 'odd')
    check('one without its order number', got and got[0][3].endswith(': U3'), got)
    check('test point in the parts list', all_told(many(0.65, TP1=foot(lib='TestPoint:TestPoint_Pad_D1.0mm')['U1']), 'listed', 'odd'))
    check('test point that is left out of it', not all_told(many(0.65, TP1=foot(lib='TestPoint:TestPoint_Pad_D1.0mm', no_bom=True)['U1']), 'listed'))
    check('a connector with holes for mounting is no hole', not all_told(many(0.65, J1=foot(lib='Connector:DSUB-9_MountingHolesOffset9mm')['U1']), 'listed'))


def copper():
    """How far apart two pads are along the copper."""
    F, I, B = 'F', 'I', 'B'
    box = lambda x, y, w=0.5, h=0.5: [(x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h)]

    def net(*tracks, vias=(), fills=(), other=F, at=(10, 0), more=()):
        n = along.Net({F: 0.0, I: 0.4, B: 1.6})
        n.pad('U1.1', (0, 0), {F: box(0, 0)})
        n.pad('C1.1', at, {other: box(*at)})
        for name, xy in more:
            n.pad(name, xy, {F: box(*xy)})
        for layer, *points in tracks:
            n.track(layer, points, 0.2)
        for xy in vias:
            n.via(xy, 0.6, {F, I, B})
        for layer, points in fills:
            n.fill(layer, points)
        return n.ways('U1.1')
    is_ = lambda got, mm, vias=0, areas=(): got and abs(got.mm - mm) < 0.02 and (got.vias, got.areas) == (vias, list(areas))
    got = net((F, (0, 0), (0, 8)), (F, (0, 8), (10, 8)), (F, (10, 8), (10, 0)))
    check('along: tracks round a corner', is_(got.get('C1.1'), 26), got)
    got = net((F, (0, 0), (5, 0)), (F, (2, 0), (2, 4)), (F, (2, 4), (10, 4)), (F, (10, 4), (10, 0)))
    check('along: a track that begins in the middle of another', is_(got.get('C1.1'), 2 + 4 + 8 + 4), got)
    got = net((F, (0, 0), (15, 0)))
    check('along: a pad in the middle of a track', is_(got.get('C1.1'), 10), got)
    got = net((F, (0, 0), (3, 0)), (B, (3, 0), (10, 0)), vias=[(3, 0)], other=B)
    check('along: a via counts its depth', is_(got.get('C1.1'), 3 + 1.6 + 7, 1), got)
    check('along: tracks on two layers without a via', not net((F, (0, 0), (3, 0)), (B, (3, 0), (10, 0)), other=B))
    check('along: tracks that end 1 mm apart', not net((F, (0, 0), (3, 0)), (F, (4, 0), (10, 0))))
    plane = [(-5, -5), (45, -5), (45, 5), (-5, 5)]
    got = net((F, (0, 0), (1.5, 0)), (F, (40, 0), (38, 0)), vias=[(1.5, 0), (38, 0)], fills=[(I, plane)], at=(40, 0))
    check('along: a plane is free, the way to it is not', is_(got.get('C1.1'), 1.5 + 0.4 + 0.4 + 2, 2, [I]), got)
    got = net(fills=[(F, [(-0.4, -0.4), (10.4, -0.4), (10.4, 0.4), (-0.4, 0.4)])])
    check('along: a narrow area counts as a track', is_(got.get('C1.1'), 10), got)
    got = net((F, (0, 0), (5, 0)), (F, (5, 0), (10, 0)), more=[('R1.1', (5, 0))])
    check('along: through another pad', is_(got.get('C1.1'), 10) and is_(got.get('R1.1'), 5), got)

    chip = 'U1 X | 1:VDD:power_input=+3V3 2:GND=GND', 'C1 100n | 1=+3V3 2=GND', 'L1 2u2 | 1=/sw 2=+3V3'

    def told_far(x, way, grounds={}):
        feet = {'U1': {'lib': 'a:b', 'value': '', 'at': [0, 0], 'angle': 0, 'side': 'front', 'silk': [], 'texts': [], 'pads': [pad('1', '+3V3', 0, 0), pad('2', 'GND', 1, 0)]},
                'C1': {'lib': 'a:c', 'value': '', 'at': [x, 0], 'angle': 0, 'side': 'front', 'silk': [], 'texts': [], 'pads': [pad('1', '+3V3', x, 0), pad('2', 'GND', x + 1, 0)]}}
        d = made(*chip, board={'footprints': feet, 'grounds': grounds, 'ways': {'U1.1': {'C1': way}} if way else {}})
        return told(d, 'far'), words.text(d)['design.txt']
    got, text = told_far(3, [31, 1, []])
    check('capacitor beside its pin, but a long way by the copper', len(got) == 1 and '31 mm (C1, 1 via, 3 straight)' in got[0][3] and 'C1 100n>GND 3.0mm (copper: 31.0mm, 1 via)' in text, (got, text))
    got, text = told_far(12, [2.3, 2, ['In1.Cu']])
    check('capacitor 12 mm off that a plane joins', not got and '12.0mm (copper: 2.3mm, 2 vias and the area on In1.Cu)' in text, (got, text))
    got, _ = told_far(40, [2.3, 2, ['In1.Cu']])
    check('capacitor 40 mm off that a plane joins', len(got) == 1 and '40 mm (C1, straight)' in got[0][3], got)
    check('capacitor near, copper a little longer', not told_far(4, [7, 0, []])[0])
    check('capacitor near, no track yet', not told_far(4, None)[0])
    got, _ = told_far(3, [6, 0, []], {'C1': [4, 'via']})
    check('capacitor near, but 6 mm by the copper and 4 more from its ground pad', len(got) == 1 and '10 mm (C1, 3 straight, 4 of it at its ground pad)' in got[0][3], got)
    check('capacitor near, ground via beside it', not told_far(3, [6, 0, []], {'C1': [0.8, 'via']})[0])


def plugging():
    """Which way a connector is plugged, and what stands in the way."""
    board = [((0, 0), (100, 0)), ((100, 0), (100, 60)), ((100, 60), (0, 60)), ((0, 60), (0, 0))]
    row = [(str(n), (n - 3, -1)) for n in range(1, 6)]  # five pads in a row; the body reaches 6 mm further on one side
    body, square = (-4, -2, 4, 5), (-4, -2.5, 4, 0.5)

    def look(name, at=(50, 30), angle=0, pads=row, box=body):
        m = mating.mouth(name, at, angle, pads, box, board)
        return m.kind, [mating_name(w) for w in m.ways], m.signs
    mating_name = checks.side_of
    check('mouth: by shape and name', look('Conn_Horizontal') == ('side', ['bottom'], ['its shape', 'its name']), look('Conn_Horizontal'))
    for angle, side in ((90, 'right'), (180, 'top'), (270, 'left')):
        check(f'mouth: turned by {angle} degrees', look('Conn_Horizontal', angle=angle)[1] == [side], look('Conn_Horizontal', angle=angle))
    check('mouth: by shape and the edge', look('XY-123', at=(50, 54)) == ('side', ['bottom'], ['its shape', 'the edge']), look('XY-123', at=(50, 54)))
    check('mouth: by shape alone it isn\'t sure', look('XY-123')[:2] == ('unsure', ['bottom']), look('XY-123'))
    check('mouth: the edge behind it contradicts', look('Conn_Horizontal', at=(50, 3))[0] == 'unsure', look('Conn_Horizontal', at=(50, 3)))
    check('mouth: by name and the edge', look('USB_X', at=(50, 58), box=square) == ('side', ['bottom'], ['its name', 'the edge']), look('USB_X', at=(50, 58), box=square))
    check('mouth: nothing says it', look('XY-123', box=square)[:2] == ('unsure', ['bottom', 'top']), look('XY-123', box=square))
    check('mouth: an outline smaller than the pads says nothing', look('USB_X', box=(-1, -0.5, 1, 6))[0] == 'unsure')
    check('mouth: upright by name', look('JST_SH_BM04B-SRSS-TB_1x04_Vertical')[0] == 'upright' and look('PinHeader_1x06_P2.54mm_Vertical')[0] == 'upright')
    check('mouth: a horizontal header is not upright', look('PinHeader_1x06_P2.54mm_Horizontal')[0] == 'side')

    around = lambda x, y, s=0.5: [(x - s, y - s), (x + s, y - s), (x + s, y + s), (x - s, y + s)]
    part = lambda x, y, high, ref='C1': mating.Part(ref, around(x, y), high, 'made up')
    own = [(46, 28), (54, 28), (54, 35), (46, 35)]
    before = lambda *parts, **o: [(p.ref, mm, aside, hit) for mm, aside, p, _, hit in mating.ahead(own, (0, 1), parts, **o)]
    for high, y, hit in ((0.65, 35.6, True), (0.35, 35.6, False), (0.6, 40, False), (0.95, 40, 'lying'), (1.6, 43.5, 'lying'), (1.8, 40, True), (1.8, 38.5, True), (None, 40, None)):
        got = before(part(50, y, high), flat=True, high=2)
        check(f'flat cable: a part {high} mm high {y - 35.5:.1f} mm before it', len(got) == 1 and got[0][3] is hit, got)
    check('flat cable: 15 mm, no more', before(part(50, 49, 3), flat=True) and not before(part(50, 51, 3), flat=True))
    check('a plug: 10 mm, no more', before(part(50, 44, 3)) and not before(part(50, 46, 3)))
    check('beside the way: not told', not before(part(56, 38, 3)) and before(part(56, 38, 3), plug=(14, 7)))
    check('behind it: not told', not before(part(50, 26, 9)))
    check('copper only: not told', not before(part(50, 38, 0)))
    check('a high plug in a low socket needs all the room', before(part(50, 38, 0.35), high=3.2, plug=(12, 7))[0][3] is True)
    check('a plug lower than its socket passes over', before(part(50, 38, 0.35), high=6, plug=(8, 4))[0][3] is False)
    check('nothing known of its height: low parts are no matter', not before(part(50, 38, 0.6)) and before(part(50, 38, 2))[0][3] is None)
    check('a taller part beside an upright one', [mm for mm, _ in mating.around(own, [part(56, 30, 9), part(56, 30, 3), part(60, 30, 9)], 5, 3)] == [1.5])
    pair = lambda gap, wide: mating.beside([('J1', own, (0, 1), wide), ('J2', [(x + gap, y) for x, y in own], (0, 1), wide)])
    check('two plugs beside each other', pair(9, 12) == [('J1', 'J2', 9, 12)] and pair(9, None) == [('J1', 'J2', 9, None)] and not pair(20, 12), (pair(9, 12), pair(20, 12)))

    said = lambda each=(), rows=(): [(i[0], i[1], i[3]) for i in checks.run(made('R1 1 | 1=/a 2=GND', board={'plugging': {'each': list(each), 'rows': list(rows), 'reach': [10, 15, 3, 3]}}))
                                     if i[1] in ('plug', 'plug_edge', 'plug_flat', 'latch', 'side_by_side')]
    item = {'way': [0, 1], 'mm': 3.0, 'aside': 0, 'what': 'C7', 'high': 1.8, 'why': 'by its 3D model', 'room': 0.75, 'hit': True}
    plug = {'ref': 'J1', 'kind': 'side', 'ways': [[0, 1]], 'signs': ['its shape', 'its name'], 'flat': True, 'high': 2, 'plug': None, 'edge': 9.0, 'ahead': [item], 'round': []}
    got = said([plug])
    check('told: a part before a flat cable', [i[:2] for i in got] == [('odd', 'plug')] and 'looks to the bottom' in got[0][2] and 'within 15 mm' in got[0][2] and 'C7 3 mm before it, 1.8 mm high (by its 3D model)' in got[0][2], got)
    check('told: a low one is not', not said([plug | {'ahead': [item | {'hit': False}]}]))
    got = said([plug | {'ahead': [item | {'hit': 'lying', 'mm': 8.0, 'high': 1.6}]}])
    check('told: in the way of a cable that lies flat, a number', [i[:2] for i in got] == [('number', 'plug_flat')] and 'C7 1.6 mm high, 8 mm before the mouth' in got[0][2], got)
    check('told: height not known, a number', [i[0] for i in said([plug | {'ahead': [item | {'hit': None, 'high': None}]}])] == ['number'])
    check('told: mouth not sure, a number', [i[0] for i in said([plug | {'kind': 'unsure', 'ways': [[0, 1], [0, -1]]}])] == ['number'])
    usb = plug | {'flat': False, 'high': 3.2, 'plug': {'name': 'USB-C plug', 'w': 12.85, 'h': 7.0}, 'ahead': [], 'edge': 4.0}
    check('told: board before the mouth of a flat socket', [i[:2] for i in said([usb])] == [('odd', 'plug_edge')] and not said([usb | {'edge': 0.4}]) and not said([usb | {'high': 7}]), said([usb]))
    check('told: plugs that collide', [i[:2] for i in said(rows=[('J1', 'J2', 9, 12)])] == [('odd', 'side_by_side')] and not said(rows=[('J1', 'J2', 13, 12)]))

    with tempfile.TemporaryDirectory() as t:
        with open(f'{t}/m.step', 'w') as f:
            f.write('( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n' + ''.join(f"#{n} = CARTESIAN_POINT('',({x},{y},{z}));\n" for n, (x, y, z) in enumerate(((-1, -2, 0), (1, 2, 1.25), (0, 1.5E0, 5.E-1)))))
        check('height of a 3D model', plugs.model_height(f'{t}/m.step') == 1.25 and plugs.model_height(f'{t}/m.step', offset=(0, 0, 0.5)) == 1.75)
        check('height of a model laid on its side', plugs.model_height(f'{t}/m.step', rotation=(90, 0, 0)) == 2 and plugs.model_height(f'{t}/m.step', scale=(1, 1, 2)) == 2.5)
        check('no model', plugs.model_height(f'{t}/none.step') is None)
    for lib, want in (('Capacitor_SMD:C_1206_3216Metric', 1.8), ('Capacitor_SMD:CP_Elec_6.3x5.4', 5.4), ('Package_SO:SOIC-8_3.9x4.9mm_P1.27mm', 2.0), ('Mine:Thing', None), ('Jumper:SolderJumper-2_P1.3mm', 0.0)):
        got = plugs.about(plugs.kind('C1' if 'Cap' in lib else 'U1', lib, '')[0], lib)[0]
        check(f'height by package: {lib}', got == want, got)


def screws():
    hole = lambda near, name='MountingHole_2.7mm_M2.5', mm=2.7, net='', value='', bodies={}: made('R1 1 | 1=/a 2=GND', board={'screws': [
        {'ref': 'H1', 'value': value, 'lib': 'MountingHole:' + name, 'at': [0, 0], 'hole': mm, 'net': net, 'near': {'F.Cu': near}, 'bodies': bodies}]})
    got = told(hole({'/a': 1.7, '/b': 3.0}), 'head', 'odd')
    check('track under the head of a screw', len(got) == 1 and 'H1 F.Cu: a 1.7 mm. ' in got[0][3], got)
    levels = lambda d: [(i[0], i[2]) for i in checks.run(d) if i[1] == 'head']
    check('track outside it, under the washer: a number', levels(hole({'/a': 2.5})) == [('number', ['washers'])], levels(hole({'/a': 2.5})))
    check('track outside both', not levels(hole({'/a': 3.1})))
    check('the body of a part under the head', 'the body of C7 1.9 mm' in told(hole({}, bodies={'F.Cu': {'C7': 1.9}}), 'head', 'odd')[0][3])
    check('ground around a hole without a net', not told(hole({'GND': 1.5}), 'head'))
    check('ground around a hole that is on another net', told(hole({'GND': 1.5}, net='CHASSIS'), 'head'))
    check('screw by the size of the hole', told(hole({'/a': 2.7}, 'MountingHole_3.2mm', 3.2), 'head') and not told(hole({'/a': 2.8}, 'MountingHole_3.2mm', 3.2), 'head'))
    check('a hole for a pin: a number to look up', levels(hole({'/a': 1.1}, 'MountingHole_2mm', 2.0, value='pin 2.0')) == [('number', ['holes'])])


def heat():
    """The large pad under a chip."""
    def chip(net='GND', parts=None, board=None, **h):
        below = solder('9', net, 0, 0, (3, 3), 9.0, 5.0, heat={'within': 0, 'beside': 0, 'drills': [], 'planes': {}, 'side': 0, 'tracks': 0} | h)
        feet = {'U1': {'lib': 'a:b', 'value': '', 'at': [0, 0], 'angle': 0, 'side': 'front', 'silk': [], 'texts': [], 'pads': [solder('1', 'VIN', 3, 0), solder('2', 'GND', 3, 1), below]}}
        d = made(*(parts or ['U1 X | 1:VDD=VIN 2:GND=GND 9:EP=' + (net or '-')]), board={'footprints': feet, 'tracks': {'GND': {'F.Cu': {'0.2': 5}}}} | (board or {}))
        return [i for i in checks.run(d) if i[1] == 'heat']
    got = chip(net=None)
    check('pad below a chip joined to nothing', [i[0] for i in got] == ['odd'] and 'joined to nothing, and nothing says' in got[0][3], got)
    got = chip(net='unconnected-(U1-EP-Pad9)', parts=['U1 X | 1:VDD=VIN 2:GND=GND 9:EP=x'])
    check('the same, marked as no-connect: to look up', [i[0] for i in got] == ['number'] and 'marked as no-connect' in got[0][3], got)
    got = chip()
    check('pad below without a via', [i[0] for i in got] == ['odd'] and 'no via in it nor within 1 mm; nothing takes' in got[0][3] and 'nothing leads to it' in got[0][3], got)
    got = chip(within=9, drills=[0.2, 0.3], planes={'In1.Cu': 900}, side=40, tracks=2)
    check('pad below with vias: a number', [i[0] for i in got] == ['number'] and '9 holes in it, 0 more within 1 mm (0.2, 0.3 mm); to In1.Cu 900 mm²; 40 mm²' in got[0][3], got)
    check('vias beside it do for a chip', [i[0] for i in chip(beside=3)] == ['number'])
    regulator = ['U1 REG | 1:IN:power_input=+5V 2:GND=GND 3:OUT:power_output=+3V3 9:EP=GND', 'U2 X | 1:VDD:power_input=+3V3 2:GND=GND']
    got = chip(parts=regulator, beside=3)
    check('not for a regulator, whose loss is told', [i[0] for i in got] == ['odd'] and 'no via in it, 3 within 1 mm' in got[0][3] and 'loses 1.7 V, so 1.7 W for each ampere' in got[0][3], got)
    got = chip(parts=[*regulator, 'L1 2u2 | 1=+3V3 2=/sw'], beside=3)
    check('no such loss where a coil is', got and 'loses' not in got[0][3], got)
    check('nothing on vias before a track is laid', not chip(board={'tracks': {}}))


def currents():
    """The narrowest copper, the next via, rings: by themselves, and what the checks say of them."""
    F, I, B = 'F', 'I', 'B'
    box = lambda x, y, w=1.0, h=1.0: [(x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h)]

    def net(*tracks, vias=(), fills=(), other=F, small=1.0):
        n = along.Net({F: 0.0, I: 0.4, B: 1.6}, {F: 0.035, I: 0.0175, B: 0.035})
        n.pad('U1.1', (0, 0), {F: box(0, 0)})
        n.pad('U2.1', (20, 0), {other: box(20, 0, small, small)})
        for layer, width, *points in tracks:
            n.track(layer, points, width)
        for at in vias:
            n.via(at, 0.6, {F, I, B}, 0.3)
        for layer, points in fills:
            n.fill(layer, points)
        return n
    kinds = lambda n, cut: [w[0] if isinstance(w, tuple) else n.joins[w][2][0] for w in cut]

    def is_(name, n, mm2, *what, count='all'):
        got, cut = n.narrowest('U1', {'U2'}, count)
        check(f'narrowest: {name}', abs(got - mm2) < 0.01 * mm2 + 1e-9 and (count == 'vias' or kinds(n, cut) == list(what)), (got, kinds(n, cut)))
    is_('the thinner of two tracks in a row', net((F, 0.5, (0, 0), (10, 0)), (F, 0.3, (10, 0), (20, 0))), 0.3 * 0.035, 'track')
    is_('two side by side', net((F, 0.5, (0, 0), (20, 0)), (F, 0.3, (0, 0), (0, 5)), (F, 0.3, (0, 5), (20, 5)), (F, 0.3, (20, 5), (20, 0))), 0.8 * 0.035, 'track', 'track')
    is_('an inner layer has less copper', net((I, 0.5, (0, 0), (20, 0)), vias=[(0, 0), (20, 0)]), 0.5 * 0.0175, 'track')
    barrel = math.pi * 0.3 * 0.02
    through = lambda *vias: net((F, 2, (0, 0), (10, 0)), (B, 2, (10, 0), (20, 0)), vias=vias, other=B)
    is_('one via', through((10, 0)), barrel, 'via')
    is_('one via, counted', through((10, 0)), 1, count='vias')
    is_('two vias, counted', through((10, 0), (10, 0.7)), 2, count='vias')
    is_('without the vias', through((10, 0)), 0.6 * 2 * 0.035, 'pad', count='tracks')
    is_('a small pad at the other end', net((F, 0.5, (0, 0), (20, 0)), small=0.1), 0.6 * 0.2 * 0.035, 'pad')
    area = [(3, -5), (25, -5), (25, 5), (3, 5)]
    is_('a wide area', net((F, 1, (0, 0), (5, 0)), fills=[(F, area)]), 0.035, 'track')
    spokes = [(3, -5), (17, -5), (17, -0.2), (19.5, -0.2), (19.5, 0.2), (17, 0.2), (17, 5), (3, 5)]
    is_('one spoke into a pad', net((F, 1, (0, 0), (5, 0)), fills=[(F, spokes)]), 0.4 * 0.035, 'area')
    is_('two areas that meet', net((F, 1, (0, 0), (5, 0)), fills=[(F, [(3, -5), (10, -5), (10, 5), (3, 5)]), (F, [(10, -4), (25, -4), (25, 4), (10, 4)])]), 0.035, 'track')
    is_('no way', net((F, 1, (0, 0), (5, 0))), 0)
    is_('a track that ends beside a pad and still lies on it', net((F, 0.4, (0, 0), (20, 1.15))), 0.4 * 0.035, 'track')

    ground = lambda fill, *vias, parts=(): net(vias=vias, fills=[(F, fill)]).hole('U1.1', F, parts)
    plain = [(-3, -3), (25, -3), (25, 3), (-3, 3)]
    slit = [(-3, -3), (2, -3), (2, 2.5), (2.5, 2.5), (2.5, -3), (25, -3), (25, 3), (-3, 3)]
    got = ground(plain, (4, 0))
    check('next via: 2.7 mm from the edge of the pad to that of the via', abs(got[0] - 2.7) < 0.15 and got[1] == 'via', got)
    got = ground(slit, (4, 0))
    check('next via: round a slit', 5 < got[0] < 5.5 and got[1] == 'via', got)
    check('next via: none within 8 mm', ground(plain, (12, 0)) == (8, None), ground(plain, (12, 0)))
    got = net(fills=[(F, [(-3, -3), (25, -3), (25, 3), (-3, 3)])], small=14).hole('U1.1', F, {'U2'})
    check('next via: the chip\'s own ground pad first', got[1] == 'pad' and abs(got[0] - 5) < 0.15, got)
    way = (F, 0.2, (0, 0), (20, 0)), (F, 0.2, (0, 0), (0, 5)), (F, 0.2, (0, 5), (20, 5)), (F, 0.2, (20, 5), (20, 0))
    got = net(*way).rings()
    check('ring: 50 mm round', got and all(r[0] == 50 for r in got), got)
    check('no ring: one way', not net(*way[:3]).rings())
    check('no ring: tracks on each other', not net(way[0], (F, 0.3, (0, 0), (12, 0)), (F, 0.3, (12, 0), (20, 0))).rings())

    mm = lambda w: w * 0.035
    track = lambda w: [['track', w, 'F.Cu', [0, 0], [9, 0]]]
    end = lambda ref, net, least, own=1.5, cut=None, via=None, tracks=None: {'ref': ref, 'net': net, 'own': own, 'least': mm(least), 'cut': cut or track(least), 'tracks': mm(tracks or least), 'via': via}
    parts = lambda fuse='FUSE': [f'F1 {fuse} | 1=VIN 2=VBUS', 'J1 X | 1=VIN 2=GND', 'U1 REG | 1:IN:power_input=VBUS 2:GND=GND']
    found = lambda name, *ends, fuse='FUSE', said=None, **board: told(made(*parts(fuse), board={'currents': list(ends)} | board, said=said), name)
    got = found('thin', end('F1', 'VIN', 0.3), end('F1', 'VBUS', 2))
    check('thin: 7 times the copper on the other side of a fuse', len(got) == 1 and got[0][2] == ('F1',) and '0.3 mm of track on F.Cu' in got[0][3] and '7 times' in got[0][3], got)
    check('thin: the same net is wide elsewhere', found('thin', end('F1', 'VIN', 0.3), end('J1', 'VIN', 3)))
    check('not thin: as narrow on both sides', not found('thin', end('F1', 'VIN', 0.3), end('F1', 'VBUS', 0.4)))
    check('not thin: a small pad', not found('thin', end('F1', 'VIN', 0.3, own=0.6), end('F1', 'VBUS', 2)))
    check('not thin: the chip\'s own pin is what is narrow', not found('thin', end('F1', 'VIN', 0.2, cut=[['pad', 'U1.1']]), end('F1', 'VBUS', 2)))
    check('thin: less than the fuse lets through', 'the fuse lets 3 A' in str(found('thin', end('F1', 'VIN', 0.4), end('F1', 'VBUS', 0.4), fuse='3A 32V')))
    check('not thin: a small fuse', not found('thin', end('F1', 'VIN', 0.4), end('F1', 'VBUS', 0.4), fuse='500mA'))
    one = {'via': [3, 4, 0.3], 'cut': [['via', 0.3, [3, 4]]]}
    got = found('single', end('F1', 'VIN', 0.5, tracks=2, **one), end('F1', 'VBUS', 2))
    check('one via between wide copper', len(got) == 1 and 'F1 VIN (0.3 mm at 3.0,4.0' in got[0][3], got)
    check('one via, a fuse of 1.5 A', found('single', end('F1', 'VIN', 0.5, **one), fuse='1.5A'))
    check('one via, a fuse of 0.5 A', not found('single', end('F1', 'VIN', 0.5, tracks=2, **one), fuse='0.5A'))
    check('one via, narrow copper: only a number', not found('single', end('F1', 'VIN', 0.5, tracks=0.6, **one), end('F1', 'VBUS', 0.6)))
    check('one via, 2 A as the person said', found('single', end('F1', 'VIN', 0.5, **one), said={'supplies': {'VIN': {'amps': 2}}}))
    check('one via, 0.2 A as the person said', not found('single', end('F1', 'VIN', 0.5, tracks=2, **one), end('F1', 'VBUS', 2), said={'supplies': {'VIN': {'amps': 0.2}}}))
    got = found('ground_end', grounds={'C1': [5.2, 'via'], 'C2': [0.4, 'via'], 'C3': [8, None]})
    check('ground ends far from a via', len(got) == 1 and 'C3 over 8 mm, C1 5.2 mm' in got[0][3] and 'C2' not in got[0][3], got)
    check('ground ends near one', not found('ground_end', grounds={'C2': [2.4, 'via']}))
    check('a signal that goes two ways', found('ring', rings={'/a': [[50, 'F.Cu', [0, 0], [20, 0]]]}))

    d = made('F1 1A | 1=VIN 2=+5V', 'L1 2u2 | 1=/sw 2=+3V3', 'L2 10u | 1=+3V3 2=/vdda', 'U1 REG | 1:VIN:power_input=+5V 2:SW:output=/sw 3:GND:power_input=GND', 'R1 0.01 | 1=+3V3 2=+3V3_A', 'R2 10k | 1=+3V3 2=/en',
             'Q1 FET | 1:G=/g 2:S=+3V3 3:D=/out', 'J1 IN | 1=VIN 2=GND', 'J2 OUT | 1=+3V3 2=GND', 'D1 red | 1:K=/led 2:A=+3V3 | lib=Device:LED', 'C1 1u | 1=+3V3_A 2=GND')
    got = checks.carriers(d)
    want = {'F1': {'VIN', '+5V'}, 'L1': {'/sw', '+3V3'}, 'U1': {'+5V', '/sw', 'GND'}, 'R1': {'+3V3', '+3V3_A'}, 'Q1': {'+3V3', '/out'}, 'J1': {'VIN', 'GND'}}
    check('what a supply\'s current goes through', got == want, got)


def carried():
    """PROJECT.power.toml before [supplies] of PROJECT.review.toml."""
    from kicad_review import __main__ as cli
    parts = ['J1 IN | 1=VBAT 2=GND', 'F1 3A | 1=VBAT 2=VMAIN', 'U1 REG | 1:IN:power_input=VMAIN 2:GND:power_input=GND 3:OUT:power_output=-5V', 'U2 X | 1:VSS:power_input=-5V 2:GND=GND', 'U3 Y | 1:VDD:power_input=VREF 2:GND=GND',
             'C1 10uF/16V | 1=VMAIN 2=GND']
    path = '[path.main]\nway = ["VBAT", "F1", "VMAIN"]\nsource = "J1"\nloads = { U1 = "1.5 A, 2.5 A for 5 ms" }\nvolts = 24\n[path.minus]\nway = ["-5V"]\nsource = "U1"\nloads = { U2 = "?" }\nvolts = 5\n[skip]\nVREF = "a reference"\n'
    old = {'supplies': {'VMAIN': {'amps': 4, 'volts': 24}, 'VREF': {'volts': 2.5}, '-5V': {'amps': 0.3}, 'VBAT': {'amps': 2}}}
    with tempfile.TemporaryDirectory() as t:
        def of(text, said=old, *more):
            with open(f'{t}/x.power.toml', 'w') as f:
                f.write(text)
            plain = made(*parts, *more, board={'tracks': {'VMAIN': {'F.Cu': {'0.2': 30}}}})
            data = plain.data | {'board': plain.data['board'] | {'footprints': {}}}
            return design.Design(data, said, notes.carried(f'{t}/x', data, said))
        d = of(path)
        check('power file: amperes and volts of a path', d.said('VMAIN')['amps'] == 1.5 and d.volts['VMAIN'] == 24 and d.said('VBAT')['amps'] == 1.5, d.supplies)
        check('power file: volts below ground stay there', d.volts['-5V'] == -5, d.volts)
        check('power file: what it leaves open, [supplies] still says; what it has no path for, too', d.said('-5V')['amps'] == 0.3 and d.volts['VREF'] == 2.5, d.supplies)
        lines = '\n'.join(d.power)
        check('power file: a contradiction is told, a number between continuous and peak is none', 'x.review.toml says otherwise of VMAIN: 4 amps, there 1.5' in lines and 'VBAT' not in lines, lines)
        check('power file: what is open is told', 'how many amps does U2 draw' in lines, lines)
        check('power file: a rating by its volts', told(d, 'rating', 'fault'), d.volts)
        got = [i for i in checks.run(d) if i[1] == 'copper' and i[2] == ['VMAIN']]
        check('power file: its copper is left to kp power', [i[0] for i in got] == ['number'] and '1.5 A by PROJECT.power.toml: `kp power`' in got[0][3], got)
        asked = '\n'.join(cli.open_questions(d, old))
        check('power file: nobody is asked again', 'amperes of' not in asked and 'volts of: VBAT  (' in asked, asked)
        lines = '\n'.join(of(path.replace('"F1"', '"F9"')).power)
        check('power file: a path that no longer fits', 'does not fit the design any more: main: no part F9' in lines, lines)
        check('power file: a slip in it', 'NOT READ' in of('[path.x]\nwya = 1\n').power[0])
        os.remove(f'{t}/x.power.toml')
        check('no power file: [supplies] as ever', notes.carried(f'{t}/x', {}, old)[0] == {} and design.Design(made(*parts).data, old).said('VMAIN')['amps'] == 4)
        with open(f'{t}/x.power.toml', 'w') as f:
            f.write(path)
        there, notes.PHYSICS = notes.PHYSICS, f'{t}/none'
        try:
            got = notes.carried(f'{t}/x', {}, old)
            check('power file, but no kicad-physics: told', not got[0] and 'NOT READ: the kicad-physics skill' in got[3][0], got)
        finally:
            notes.PHYSICS = there


def rails():
    """A supply in pieces: joined by 0 ohm, beads, fuses."""
    from kicad_review import __main__ as cli
    feed = ['U1 REG | 1:IN:power_input=VIN 2:GND=GND 3:OUT:power_output=Net-(U1-OUT)', 'U2 X | 1:VDD:power_input=/rail 2:GND=GND', 'C1 1u | 1=/rail 2=GND']
    d = made(*feed, 'R1 0 | 1=Net-(U1-OUT) 2=/rail')
    asked = '\n'.join(cli.open_questions(d, {}))
    check('rail behind 0 ohm is a supply', d.supply('/rail') and d.supply('Net-(U1-OUT)') and d.piece('Net-(U1-OUT)') == '/rail', d.rails)
    check('asked for once, by its name', 'volts of: VIN, rail ' in asked and 'Net-(' not in asked, asked)
    text = words.text(d)['design.txt']
    check('dump: its pieces together', 'Net-(U1-OUT) (volts not known), one supply with rail' in text and 'U2 X pin' not in text, text)
    check('through 100 ohm it is none', not made(*feed, 'R1 100 | 1=Net-(U1-OUT) 2=/rail').rails)
    check('nor through a link that is not fitted', not made(*feed, 'R1 0 | 1=Net-(U1-OUT) 2=/rail | dnp=1').rails)
    d = made('U2 X | 1:VDD:power_input=/chip 2:EN:input=/en', 'FB1 600R | 1=+3V3 2=/chip', 'C1 1u | 1=/chip 2=GND', 'C2 1u | 1=+3V3 2=GND', 'R2 0 | 1=+3V3 2=/en', 'C3 1n | 1=/en 2=GND')
    check('volts go through a bead', d.volts.get('/chip') == 3.3, d.volts)
    check('an enable tied to a supply is no piece of it', not d.supply('/en') and '/en' not in d.volts, d.rails)
    d = made('R1 0 | 1=+5V 2=/x', 'R2 0 | 1=+3V3 2=/x', 'C1 1u | 1=/x 2=GND', 'C2 1u | 1=+5V 2=GND', 'C3 1u | 1=+3V3 2=GND')
    check('a net between two supplies has no volts', '/x' not in d.volts and d.volts['+5V'] == 5 and d.volts['+3V3'] == 3.3, d.volts)


def sheets():
    """One name on several sheets."""
    both = ['U1 A | 1:SDA=/a/SDA 2:SCL=/a/SCL', 'U2 B | 1:SDA=/a/SDA 2:SCL=/a/SCL', 'R1 4k7 | 1=/a/SDA 2=+3V3',
            'U3 A | 1:SDA=/b/SDA 2:SCL=/b/SCL', 'U4 B | 1:SDA=/b/SDA 2:SCL=/b/SCL', 'R2 4k7 | 1=/b/SDA 2=+3V3', 'R3 10k | 1=/b/ONE 2=GND']
    d = made(*both)
    text = words.text(d)['design.txt']
    check('dump: a name of two sheets is told with its sheet', 'R1 4k7 | fp | /a/SDA - +3V3' in text and 'R2 4k7 | fp | /b/SDA - +3V3' in text and '| ONE - GND' in text, text)
    keys = [w for i in told(d, 'pullup', 'fault') for w in i[2]]
    check('checks: a key for each of them', sorted(keys) == ['/a/SCL', '/b/SCL'], told(d, 'pullup'))
    check('found by either name', d.of_name('SDA') == ['/a/SDA', '/b/SDA'] and d.of_name('/b/SDA') == ['/b/SDA'] and d.of_name('ONE') == ['/b/ONE'])
    with tempfile.TemporaryDirectory() as t:
        from kicad_review import __main__ as cli
        notes.accept(d, f'{t}/x', 'pullup:/a/SCL', ['/a/SCL'], 'inside the chip')
        left = cli.told(d, notes.read(f'{t}/x'))['fault']
        check('accepted on one sheet, told on the other', len(left) == 2 and 'pullup:/b/SCL' in left[1], left)


def shared():
    """Each pin on a net has its own distance to the capacitors, also where the rest is told at the first."""
    others = [f'U{n} X | 1:A=/v 2=GND 3=/n{n}' for n in range(2, 9)]
    d = made('U1 X | 1:A=/v 2=GND 3:B=/v', 'C1 100n | 1=/v 2=GND', *others, board={'footprints': {
        'U1': {'lib': 'a:b', 'value': '', 'at': [0, 0], 'angle': 0, 'side': 'front', 'silk': [], 'texts': [], 'pads': [pad('1', '/v', 0, 0), pad('2', 'GND', 1, 0), pad('3', '/v', 20, 0)]},
        'C1': {'lib': 'a:c', 'value': '', 'at': [21, 0], 'angle': 0, 'side': 'front', 'silk': [], 'texts': [], 'pads': [pad('1', '/v', 21, 0), pad('2', 'GND', 22, 0)]}}})
    text = words.text(d)['design.txt']
    check('dump: the second pin on a net with its own distance', 'C1 100n>GND 21.0mm' in text and 'as at U1.1; from here: capacitors C1 100n 1.0mm' in text, text)


def outside():
    """What goes out, without going out: `curl` and `kb` are stood in for."""
    from kicad_review import __main__ as cli
    real, sent = subprocess.run, []

    def answer(code, end, page='', kb=''):
        def run(command, **_):
            sent.append(command)
            if command[0] == 'curl':
                with open(command[command.index('-o') + 1], 'w') as f:
                    f.write(page)
            return subprocess.CompletedProcess(command, 0, f'{code} {end}' if command[0] == 'curl' else kb, '')
        return run

    def tried(run, call):
        out = io.StringIO()
        cli.subprocess.run = run
        try:
            with contextlib.redirect_stdout(out):
                call()
        except SystemExit as e:
            return str(e)
        finally:
            cli.subprocess.run = real
        return out.getvalue()
    order = lambda *numbers: cli.main(cli.p.parse_args(['order', *numbers]))
    page = '<title>CL05B104KO5NNNC | Datasheet | Samsung Electro-Mechanics | LCSC Electronics</title>'
    kb, cli.KB = cli.KB, '/nowhere/kb'
    try:
        with tempfile.TemporaryDirectory() as t:
            tried(answer(200, 'https://x.example/a.pdf'), lambda: cli.get('https://x.example/a.pdf', f'{t}/a'))
            command = ' '.join(sent[-1])
            check('a program says that it is one', '-A kicad-review (a program' in command and not re.search(r'mozilla|chrom|safari|firefox|edg|opera|webkit|gecko', command, re.I), command)
            check('no headers, no origin, no cookies', not re.search(r' (-H|--header|-e|--referer|-b|--cookie|-c|-x|--proxy) ', command), command)
            got = tried(answer(403, 'https://x.example/a.pdf'), lambda: cli.get('https://x.example/a.pdf', f'{t}/b'))
            check('a refusal is told as one', 'x.example refuses (403)' in got, got)
            here = os.getcwd()
            os.chdir(t)
            try:
                temporary, tempfile.tempdir = tempfile.tempdir, t
                got = tried(answer(200, 'https://x.example/a.pdf', '%PDF-', 'words\f'), lambda: cli.main(cli.p.parse_args(['fetch', 'https://x.example/a.pdf'])))
                check('fetch outside a project: goes out, asks no KiCad', 'curl' in [c[0] for c in sent] and os.path.basename(cli.KC) not in str(sent) and 'no-project' in got and 'next reboot' in got, got)
            finally:
                tempfile.tempdir = temporary
                os.chdir(here)
        got = tried(answer(200, 'https://www.lcsc.com/datasheet/C1525.pdf', page), lambda: order('C1525'))
        check('order number: part and volts', 'CL05B104KO5NNNC by Samsung' in got and '16 V' in got and 'stock not told' in got, got)
        got = tried(answer(200, 'https://www.lcsc.com/', '<title>LCSC Electronics</title>'), lambda: order('C99999999'))
        check('order number that LCSC has no page for', 'no page for it' in got, got)
        cli.KB, before = __file__, len(sent)
        got = tried(answer(200, '', '', '(first use: building the index)\nC1525  CL05B104KO5NNNC (Samsung)  100nF 16V X7R\n'), lambda: order('C1525'))
        check('order number: the parts search first, nothing sent', 'CL05B104KO5NNNC (Samsung)' in got and '16 V' in got and [c[0] for c in sent[before:]] == [cli.KB], (got, sent[before:]))
        before = len(sent)
        got = tried(answer(200, 'https://www.lcsc.com/datasheet/C1525.pdf', page, 'C1525: not in the snapshot\n'), lambda: order('C1525'))
        check('order number that the parts search lacks', [c[0] for c in sent[before:]] == [cli.KB, 'curl'] and 'CL05B104KO5NNNC by' in got, (got, sent[before:]))
    finally:
        cli.KB = kb


def kept():
    """Data sheets in a project's .local/, without going out: `curl` and `pdftotext` are stood in for, git is the real one."""
    from kicad_review import __main__ as cli
    real, sent = subprocess.run, []
    site = {}  # {address: (code, what it sends)}

    def run(command, **o):
        if command[0] == 'curl':
            sent.append(command[-1])
            code, page = site[command[-1]]
            with open(command[command.index('-o') + 1], 'w') as f:
                f.write(page)
            return subprocess.CompletedProcess(command, 0, f'{code} {command[-1]}', '')
        if command[0] == 'pdftotext':
            with open(command[-2]) as f:
                return subprocess.CompletedProcess(command, 0, f.read()[5:], '')
        return real(command, **o)

    def fetch(*arguments):
        out, sent[:] = io.StringIO(), []
        cli.subprocess.run = run
        try:
            with contextlib.redirect_stdout(out):
                cli.main(cli.p.parse_args(['-p', project, 'fetch', *arguments]))
        except SystemExit as e:
            return str(e)
        finally:
            cli.subprocess.run = real
        return out.getvalue()

    with tempfile.TemporaryDirectory() as t:
        project, sheets = f'{t}/board', f'{t}/.local/datasheets'
        open(project + '.kicad_pro', 'w').close()
        real(['git', 'init', '-q', t], check=True)
        said = lambda text: '%PDF-' + f'{text} {"word " * 60}\fsecond page\f'
        site['https://x.example/XY12.pdf'] = 403, ''
        got = fetch('https://x.example/XY12.pdf')
        check('a refused fetch leaves nothing', 'refuses' in got and not os.path.exists(f'{t}/.local'), got)
        site['https://x.example/XY12.pdf'] = 200, '<html>'
        got = fetch('https://x.example/XY12.pdf')
        check('a web page instead of a PDF leaves nothing', 'is no PDF' in got and not os.path.exists(f'{t}/.local'), got)
        site['https://x.example/XY12.pdf'] = 200, said('first')
        got = fetch('https://x.example/XY12.pdf')
        check('fetch: sheet, text, source', sorted(os.listdir(sheets)) == ['XY12.pdf', 'XY12.txt', 'sources.tsv'] and '(2 pages' in got and 'git would' not in got, got)
        check('fetch: git sees nothing of it', not real(['git', '-C', t, 'status', '--porcelain', '-uall', '.local'], capture_output=True, text=True).stdout)
        site['https://x.example/XY12.pdf'] = 200, said('newer')
        got = fetch('https://x.example/XY12.pdf')
        check('a second fetch does not go out, and names the source', not sent and 'was there' in got and 'from: https://x.example/XY12.pdf, 20' in got and 'first' in got, (sent, got))
        got = fetch('https://y.example/xy12.pdf')
        check('the same name from another address: told', not sent and 'You asked for https://y.example' in got, (sent, got))
        got = fetch('https://x.example/XY12.pdf', '--again')
        check('--again: anew, one file', len(sent) == 1 and 'newer' in got and len(os.listdir(sheets)) == 3, (sent, got))
        site['https://x.example/XY12.pdf'] = 500, ''
        got = fetch('https://x.example/XY12.pdf', '--again')
        check('--again that fails: the old one stays', 'nothing at that address' in got and 'newer' in open(f'{sheets}/XY12.txt').read(), got)
        site['https://y.example/ds?id=7'] = 200, said('other')
        fetch('https://y.example/ds?id=7', '--as', 'AB/7')
        check('--as: the name, without a slash', os.path.exists(f'{sheets}/AB-7.pdf'), os.listdir(sheets))
        sheet = 'https://datasheet.lcsc.com/lcsc/77.pdf'
        site['https://www.lcsc.com/datasheet/C777.pdf'] = 200, f'<title>QQ5 | Datasheet | Invented | LCSC</title> {sheet}'
        site[sheet] = 200, said('by number')
        got = fetch('C777')
        check('by order number: the maker\'s part number', len(sent) == 2 and os.path.exists(f'{sheets}/QQ5.pdf') and f'from: {sheet}' in got, (sent, got))
        got = fetch('C777')
        check('by order number a second time: nothing goes out', not sent and 'was there' in got, (sent, got))
        site['https://x.example/SCAN1.pdf'] = 200, '%PDF-'
        got = fetch('https://x.example/SCAN1.pdf')
        check('a scan is kept, and told', 'it is a scan' in got and os.path.exists(f'{sheets}/SCAN1.pdf') and not os.path.exists(f'{sheets}/SCAN1.txt'), got)
        with open(f'{t}/.local/.gitignore', 'w') as f:
            f.write('*.log\n')
        got = fetch('C777')
        check('.local/ that git does not ignore: told, and left so', 'git would take it' in got and open(f'{t}/.local/.gitignore').read() == '*.log\n', got)


def cut():
    """`kr page` on a made-up page: pdftoppm is stood in for."""
    from kicad_review import page
    real = subprocess.run
    size = lambda png: (int.from_bytes(png[16:20], 'big'), int.from_bytes(png[20:24], 'big'))

    def run(command, **_):
        high = int(command[command.index('-scale-to') + 1])
        wide = high // 2
        # white, and the first byte is one that reads as a blank: a header is not to be split at blanks
        return subprocess.CompletedProcess(command, 0, b'P6\n%d %d\n255\n' % (wide, high) + b'\n' + b'\xff' * (3 * wide * high - 1), b'')
    page.subprocess.run = run
    try:
        png, wide, high = page.picture('x.pdf', 1)
        check('page: whole, with its size', (wide, high) == (750, 1500) == size(png) and png.startswith(b'\x89PNG'), (wide, high))
        rows = page.drawn('x.pdf', 1, 200)
        page.grid(rows)
        check('page: a line at 50 %, none at 52 %', rows[97][150:153] == bytes((255, 140, 140)) and rows[97][156:159] == b'\xff' * 3, rows[97][150:159])
        png, wide, high = page.picture('x.pdf', 1, [10, 20, 60, 70])
        check('page: a box, enlarged', (wide, high) == (750, 1500) == size(png), (wide, high))
    finally:
        page.subprocess.run = real


def accepted():
    """What the person accepts is left out until the part changes."""
    from kicad_review import __main__ as cli  # noqa: F401  (importing runs nothing)
    parts = ['R1 51K | 1=/a 2=GND | MPN=0402WGF5101TCE']
    with tempfile.TemporaryDirectory() as t:
        d = made(*parts)
        notes.accept(d, f'{t}/x', 'value:R1', ['R1'], 'he said "fine"\nand more')
        said = notes.read(f'{t}/x')
        by = cli.told(d, said)
        check('accepted: not told again', len(by['fault']) == 1 and 'value:R1' in by['accepted'][1], by)
        changed = made(parts[0].replace('/a', '/b'))
        by = cli.told(changed, said)
        check('accepted, but changed since: told again', len(by['fault']) == 2 and 'changed' in by['accepted'][1], by)
        holes = lambda *refs: made(*(f'{ref} X | 1=/a 2=GND' for ref in ('U1', 'U2')), board={'footprints': {
            ref: {'lib': 'a:b', 'value': '', 'at': [0, 0], 'angle': 0, 'side': 'front', 'silk': [], 'texts': [], 'pads': [solder('1', '/a', 0, 0, via=[-0.2, 0, 0, 'tented'])]} for ref in refs}})
        notes.accept(holes('U1'), f'{t}/y', 'wick:in_pads', ['in_pads'], 'filled')
        said = notes.read(f'{t}/y')
        check('accepted for the whole board: not told again', not any('in_pads' in l for l in cli.told(holes('U1'), said)['odd']))
        check('accepted for the whole board, one more since: told again', any('in_pads' in l for l in cli.told(holes('U1', 'U2'), said)['odd']))


# ---- pin tables ----

TABLE = '''                        MADE-UP DATA SHEET                         FT999

 Pin Functions
             PIN                      I/O     DESCRIPTION
 NAME      SOIC    QFN
 VCC        8       1       P       Supply, 2.7 V to 5.5 V. See the drawing in section 9
 GND       4, 5     2       P       Ground
 SDA        3       4      I/O      Serial data. Open drain; needs a pull-up of 1 k to 10 k, see page 7
 SCL        2       3       I       Serial clock input, up to 400 kHz
 CS         7       5       I       Chip select, low for access
 MODE/
            1       6       I       Selects the address with pin 6
 ADDR
 INT        6       7       O       Interrupt output, open drain
\f
 Absolute maximum
 SDA, SCL           -0.3    6     V
 CS, INT            -0.3    VCC + 0.3    V
'''


def tables():
    right = {'1': 'MODE/ADDR', '2': 'SCL', '3': 'SDA', '4': 'GND', '5': 'GND', '6': 'INT', '7': '~{CS}', '8': 'VCC'}
    with tempfile.NamedTemporaryFile('w', suffix='.txt') as f:
        f.write(TABLE)
        f.flush()

        def of(names):
            return pins.compare({'pins': [{'num': n, 'name': a, 'net': '/n' + n} for n, a in names.items()]}, f.name)
        got = of(right)
        check('pins: all right but the one written over two lines', got[0].startswith('7 of 8') and not [l for l in got if l.startswith('DIFFERS')] and [l for l in got if l.startswith('READ YOURSELF 1 ')], got)
        got = of(right | {'2': 'SDA', '3': 'SCL'})
        check('pins: two swapped', len([l for l in got if l.startswith('DIFFERS')]) == 2, got)
        got = of(right | {'2': 'SCL', '3': 'CS', '7': 'SDA'})
        check('pins: swapped ones named', sorted(l.split()[1] for l in got if l.startswith('DIFFERS')) == ['3', '7'], got)
        got = of({'1': 'VCC', '2': 'GND', '4': 'SDA', '3': 'SCL', '5': 'CS', '7': 'INT', '6': 'MODE/ADDR'})
        check('pins: the column of the other package', got[0].startswith('6 of 7') and not [l for l in got if l.startswith('DIFFERS')], got)
        got = of(right | {'2': 'SDA', '3': 'SCL', '9': 'GND'})
        check('pins: the pad below is left to the reader', [l for l in got if l.startswith('READ YOURSELF 9')], got)
        f.seek(0), f.truncate()
        f.write('  X99  Top view\n   VC 1        8 VSW\n   FB 2        7 GND\n  NFB 3   GND S\n  S/S 4        5 VIN\n')
        f.flush()
        got = of({'1': 'VC', '2': 'FB', '3': 'NFB', '4': 'S/S', '5': 'VIN', '6': 'GND_S', '7': 'GND', '8': 'VSW'})
        check('pins: a drawing with both sides in a line', got[0].startswith('6 of 8') and not [l for l in got if l.startswith('DIFFERS')], got)
        f.seek(0), f.truncate()
        f.write('# typed\n1 1OUT\n2 1IN-\n3 1IN+\n4 VCC-\n5, 6 GND\n7-8 VCC/VP\n')
        f.flush()
        typed = lambda names: pins.compare_typed({'pins': [{'num': n, 'name': a, 'net': 'n'} for n, a in names.items()]}, f.name)
        fine = {'1': 'OUT', '2': 'IN-', '3': 'IN+', '4': 'V-', '5': 'GND', '6': 'GND', '7': 'VCC', '8': 'VP'}
        check('pins: a typed table that agrees', typed(fine) == ['8 of 8 pins agree with what was typed'], typed(fine))
        got = typed({**fine, '2': 'IN+', '3': 'IN-'} | {'9': 'EP'})
        check('pins: a typed table that differs', [l.split(':')[0] for l in got[1:]] == ['DIFFERS 2', 'DIFFERS 3', 'NOT TYPED 9 EP (n)'], got)
        f.seek(0), f.truncate()
        f.write(TABLE)
        f.flush()
        got = pins.compare({'pins': [{'num': n, 'name': a, 'net': 'n'} for n, a in right.items()]}, f.name, column=2)
        check('pins: a column that is named', any(l.startswith('DIFFERS 8') and 'another package' in l for l in got) or 'So few' in got[1], got)
        f.seek(0), f.truncate()
        f.write('  X99  Top view\n   VC 1        8 VSW\n')
        f.flush()
        got = of({'1': 'FOO', '2': 'BAR', '3': 'BAZ'})
        check('pins: another part\'s data sheet', 'no table' in got[0], got)
        # a sheet whose tables are pictures: which page to look at
        pages = ['Contents\n' + 'Pin Configuration ........ 3\n' * 5, 'Features', 'Pin Functions', 'Terminal Functions']
        listed = 'page num type\n----\n' + ''.join(f'{p} 0 image {w} {h} rgb 3 8 jpeg no 9 0 {ppi} {ppi} 9K 9%\n' for p, w, h, ppi in ((2, 900, 900, 150), (3, 900, 600, 150), (4, 60, 60, 300)))
        real, pins.subprocess.run = subprocess.run, lambda *a, **_: subprocess.CompletedProcess(a, 0, listed, '')
        try:
            got = pins.unread(pages, f.name)
            check('pins: tables that are pictures', 'are pictures' in got and 'look at page 3 (' in got and '-f 3 -l 3' in got, got)
            check('pins: a drawing instead of a table', 'page 4 speaks of pins' in pins.unread(['', '', '', pages[3]], f.name))
            check('pins: nothing on pins', 'large picture, on page 2, 3 (' in pins.unread(['', 'x', 'y'], f.name), pins.unread(['', 'x', 'y'], f.name))
        finally:
            pins.subprocess.run = real


# ---- KiCad's demos ----

# demo: its faults, looked at by hand. True ones, as far as the design's data goes
FOUND = {
    'pic_programmer/pic_programmer': [],
    'stickhub/StickHub': [],
    'royalblue54L_feather/RoyalBlue54L-Feather': ['drill:vias'],  # all 183 have 0.00001 mm in the file
    'cm5_minima/CM5_MINIMA_3': [],
    'interf_u/interf_u': [],
    'complex_hierarchy/complex_hierarchy': [],
    'multichannel/multichannel_mixer': [],
    'kit-dev-coldfire-xilinx_5213/kit-dev-coldfire-xilinx_5213': [],
    'tiny_tapeout/tinytapeout-demo': [],
    'openair-max/One-Air-Max': ['value:C53'],                # 0.1uF by its value, 100 pF by its order number
    'video/video': ['polarity:D1'],                          # DO-34 with the band at pad 1; the old symbol has the anode there
    'sonde xilinx/sonde xilinx': ['polarity:D1'],            # the same
}
# {demo: {check, with its part if there is a line for each: words of it}}: what they say of the copper that carries current, of ground ends and rings: each looked at in a picture, or proven (the ring stays joined without the track)
COPPER = {
    'multichannel/multichannel_mixer': {'single': 'J5 +12V'},  # all of +12V, 1.5 mm of track on both sides
    'kit-dev-coldfire-xilinx_5213/kit-dev-coldfire-xilinx_5213': {'thin F201': '0.4 mm of track', 'thin VR201': '0.4 mm of track', 'ground_end': 'C101 '},  # 0.4 mm for all that the board takes; the tab of the regulator
    'tiny_tapeout/tinytapeout-demo': {'ground_end': 'C43 '},
    'openair-max/One-Air-Max': {'thin F1': '0.25 mm of track', 'single': 'F1 +5V', 'ground_end': 'C73 '},  # 0.25 mm behind a fuse of 2 A
    'video/video': {'ring': 'PTADR-', 'ground_end': 'C71 '},
}
# small ones that all.sh runs as one part: a round of ten parts or fewer has a queue of its own
TOGETHER = [['sonde xilinx/sonde xilinx', 'complex_hierarchy/complex_hierarchy', 'interf_u/interf_u'], ['multichannel/multichannel_mixer', 'pic_programmer/pic_programmer'],
            ['stickhub/StickHub', 'openair-max/One-Air-Max']]
NOT_IN_NETLIST = {'J701.M1'}  # cm5_minima: on GND in KiCad and in `kc describe`; kicad-cli leaves this part's four mounting pins out of the netlist
EDIT = '''
r = next(p for p in sch.parts() if p.ref == 'R1')
with sch.edit('Another value') as e: e.set('R1', value='123k')
'''


def netlist(kicad_cli, sheet, t):
    """{ref.pin: net} and {ref: value} as kicad-cli writes them, from the files."""
    subprocess.run([kicad_cli, 'sch', 'export', 'netlist', '--format', 'kicadxml', '-o', f'{t}/n.xml', sheet], check=True, capture_output=True)
    x = ET.parse(f'{t}/n.xml').getroot()
    nets = {f'{n.get("ref")}.{n.get("pin")}': net.get('name') for net in x.findall('./nets/net') for n in net.findall('node') if not net.get('name').startswith('unconnected-')}
    return nets, {c.get('ref'): c.findtext('value') for c in x.findall('./components/comp')}


# tiny_tapeout has none of these; put into its file: the outlines and pads of U2 moved off its origin, a via in R1.2 one without mask beside R1.1, a smaller pad at the hole MT2 and a track 2 mm from its middle, no ground via near U3, no holes under U6, the track from U6.23 to its capacitor C40 on a way round of 22 mm
PLANTED = 'tiny_tapeout'


def plant(path, data):
    with open(path) as f:
        text = f.read()
    feet = data['board']['footprints']
    start = next(m.start() for m in re.finditer(r'\n\t\(footprint ', text) if '"Reference" "U2"' in text[m.start():text.index('\n\t)', m.start())])
    end = text.index('\n\t)', start)
    head = text.index('(at ', start) + 4  # its own place stays
    moved = re.sub(r'\((at|start|mid|end|center|xy) (-?[\d.]+) ', lambda m: f'({m[1]} {float(m[2]) + 0.9:g} ', text[head:end])
    text = text[:head] + moved + text[end:]
    x, y = feet['U6']['at']  # the holes under it are footprints of one hole each
    text = re.sub(r'\n\t\(footprint "[^"]*StitchingVia[^"]*".*?\n\t\)', lambda m: '' if math.dist(tuple(map(float, re.search(r'\n\t\t\(at (\S+) ([^\s)]+)', m[0]).groups())), (x, y)) < 5 else m[0], text, flags=re.S)
    x, y = feet['U3']['at']
    text = re.sub(r'\n\t\(via\n\t\t\(at (\S+) ([^)]+)\).*?\n\t\)', lambda m: '' if '(net 1)' in m[0] and math.dist((float(m[1]), float(m[2])), (x, y)) < 12 else m[0], text, flags=re.S)
    one, two = (next(q for q in feet['R1']['pads'] if q['num'] == n) for n in '12')
    vias = ((one['at'][0] - one['size'][0] / 2 - 0.25, one['at'][1]), two['at'])
    text = text[:text.rindex(')')] + ''.join(f'\t(via (at {x:.4f} {y:.4f}) (size 0.4) (drill 0.3) (layers "F.Cu" "B.Cu") (tenting (front no) (back no)) (net 1) (uuid "00000000-0000-4000-8000-00000000000{n}"))\n'
                                             for n, (x, y) in enumerate(vias)) + ')\n'
    start = next(m.start() for m in re.finditer(r'\n\t\(footprint ', text) if '"Reference" "MT2"' in text[m.start():text.index('\n\t)', m.start())])
    end = text.index('\n\t)', start)
    text = text[:start] + text[start:end].replace('(size 6.4 6.4)', '(size 3.6 3.6)') + text[end:]  # else its own pad fills the place of the head
    (x, y), n = feet['C40']['pads'][0]['at'], re.search(r'\(net (\d+) "/RP2040/DVDD"\)', text)[1]
    last = re.search(rf'\n\t\(segment\n\t\t\(start {x:g} {y:g}\)\n\t\t\(end (\S+) (\S+)\).*?\n\t\)', text, flags=re.S)
    round_ = [(float(last[1]), float(last[2])), (x + 11, float(last[2])), (x + 11, y), (x, y)]
    text = text[:last.start()] + ''.join(f'\n\t(segment (start {a:g} {b:g}) (end {c:g} {d:g}) (width 0.16) (layer "F.Cu") (net {n}) (uuid "00000000-0000-4000-8000-00000000001{k}"))'
                                         for k, ((a, b), (c, d)) in enumerate(zip(round_, round_[1:]))) + text[last.end():]
    x, y = feet['MT2']['at']
    text = text[:text.rindex(')')] + f'\t(segment (start {x + 2.1:g} {y - 1:g}) (end {x + 2.1:g} {y + 1:g}) (width 0.2) (layer "F.Cu") (net 2) (uuid "00000000-0000-4000-8000-000000000009"))\n)\n'
    with open(path, 'w') as f:
        f.write(text)


def plant_cable(path, data):
    """cm5_minima: the socket J802 for a flat cable 9 mm in from the edge that its mouth looks over, C711 (1.25 mm high) 3 mm before it, C102 (0.5 mm) beside that"""
    with open(path) as f:
        text = f.read()
    j = data['board']['footprints']['J802']  # turned by 90 degrees: what is down in the footprint is to the right on the board
    x, y = j['at'][0] - 9, j['at'][1]
    mouth = x + j['middles']['body'][1] + j['spans']['body'][1] / 2
    for ref, place in (('J802', (x, y)), ('C711', (mouth + 4, y)), ('C102', (mouth + 4, y + 4))):
        start = next(m.start() for m in re.finditer(r'\n\t\(footprint ', text) if f'"Reference" "{ref}"' in text[m.start():text.index('\n\t)', m.start())])
        text = text[:start] + re.sub(r'\n\t\t\(at \S+ [^\s)]+', '\n\t\t(at {:g} {:g}'.format(*place), text[start:], count=1)
    with open(path, 'w') as f:
        f.write(text)


def demos(names):
    kc, kr = (f'{ROOT}/skills/{s}/scripts/{c}' for s, c in (('kicad', 'kc'), ('kicad-review', 'kr')))
    prefix = os.environ.get('KICAD_AGENT_PREFIX', f'{ROOT}/dist/lovely-kicad')
    for name in names or FOUND:
        name = next(n for n in FOUND if name in n)
        with tempfile.TemporaryDirectory(prefix='kr') as t:
            env = dict(os.environ, TMPDIR=t)
            shutil.copytree(f'{DEMOS}/{os.path.dirname(name)}', f'{t}/d')
            project = f'{t}/d/{os.path.basename(name)}'
            run = lambda *a, **o: subprocess.run([*a[:1], '-p', project, *a[1:]], env=env, capture_output=True, text=True, **o)
            started = run(kc, 'start')
            if started.returncode:
                check(f'{name}: start', False, started.stderr)
                continue
            try:
                got = run(kr, 'read')
                check(f'{name}: read', got.returncode == 0, got.stderr)
                faults = [l.split()[0] for l in got.stdout.split('ODD:')[0].split('FAULTS:')[-1].split('\n')[1:] if l.startswith('  ')]
                check(f'{name}: faults told {faults}', faults == FOUND[name], got.stdout[:1500])
                run(kc, 'py', f'{ROOT}/skills/kicad-review/scripts/kicad_review/read.py', f'{t}/x.json')
                if a.keep:
                    shutil.copy(f'{t}/x.json', f'{a.keep}/{name.split("/")[0].replace(" ", "_")}.json')
                with open(f'{t}/x.json') as f:
                    data = json.load(f)
                got = {i[1] + (f' {i[2][0]}' if i[1] == 'thin' else ''): i[3] for i in checks.run(design.Design(copy.deepcopy(data))) if i[0] == 'odd' and i[1] in ('thin', 'single', 'ground_end', 'ring')}
                want = COPPER.get(name, {})
                check(f'{name}: of its copper {sorted(got)}', set(got) == set(want) and all(want[k] in got[k] for k in want), got)
                nets, values = netlist(f'{prefix}/bin/kicad-cli', project + '.kicad_sch', t)
                mine = {f'{r}.{q["num"]}': q['net'].replace('{slash}', '/') for r, p in data['parts'].items() for q in p['pins'] if q['net'] and f'{r}.{q["num"]}' not in NOT_IN_NETLIST}
                nets = {k: v.replace('{slash}', '/') for k, v in nets.items()}
                check(f'{name}: {len(nets)} pins on the nets of kicad-cli\'s netlist', mine == nets, [(k, mine.get(k), nets.get(k)) for k in {*mine, *nets} if mine.get(k) != nets.get(k)][:8])
                check(f'{name}: {len(values)} parts with their values', {r: p['value'] or '~' for r, p in data['parts'].items()} == {r: v for r, v in values.items()}, '')
                if name.startswith('pic_programmer'):
                    run(kc, 'start', '--convert')
                    edited = run(kc, 'py', input=EDIT)
                    got = run(kr, 'again', 'R1')
                    check('an edit that no file has yet is seen', '123k' in got.stdout, edited.stderr + got.stdout)
                if name.startswith('cm5_minima'):
                    in_way = lambda d: [i[3] for i in checks.run(d) if i[:2] == ('odd', 'plug') and i[2] == ['J802']]
                    check('nothing before the flat cable', not in_way(design.Design(data)), in_way(design.Design(data)))
                    run(kc, 'stop', '--discard')
                    plant_cable(project + '.kicad_pcb', data)
                    run(kc, 'start')
                    run(kc, 'py', f'{ROOT}/skills/kicad-review/scripts/kicad_review/read.py', f'{t}/x.json')
                    got = in_way(design.load(f'{t}/x.json'))
                    check('planted: a capacitor before a flat cable, not the low one', len(got) == 1 and 'looks to the right' in got[0] and re.search(r'C711 [23](\.\d)? mm before it, 1\.\d+ mm high', got[0]) and 'C102' not in got[0], got)
                if name.startswith(PLANTED):
                    before = design.Design(data)
                    check('nothing of what is planted is told before', not [i for i in checks.run(before) if i[0] == 'odd' and i[1] in ('origin', 'return', 'head', 'heat', 'far') or i[1] == 'wick' and 'R1.' in i[3]])
                    run(kc, 'stop', '--discard')
                    plant(project + '.kicad_pcb', data)
                    started = run(kc, 'start')
                    run(kc, 'py', f'{ROOT}/skills/kicad-review/scripts/kicad_review/read.py', f'{t}/x.json')
                    found = checks.run(design.load(f'{t}/x.json'))
                    of = lambda name: [i for i in found if i[1] == name and i[0] == 'odd']
                    check('planted: origin off the middle', [i[2] for i in of('origin')] == [['U2']] and '0.90 mm' in of('origin')[0][3], started.stderr or of('origin'))
                    check('planted: no ground via near the regulator', any('U3' in i[2] for i in of('return')), of('return'))
                    check('planted: no via under a chip', [i[2] for i in of('heat')] == [['U6']] and 'no via in it nor within 1 mm' in of('heat')[0][3], of('heat'))
                    check('planted: a capacitor beside its pin, a long way round', len(of('far')) == 1 and re.search(r'U6.23 RP2040 \d+ mm \(C4\d', of('far')[0][3]), of('far'))
                    check('planted: track under the head of a screw', len(of('head')) == 1 and 'MT2 F.Cu: ' in of('head')[0][3] and '2.0 mm' in of('head')[0][3], of('head'))
                    check('planted: via in a pad, via beside a pad', [i[2] for i in of('wick') if 'R1.2' in i[3]] == [['in_pads']] and [i[2] for i in of('wick') if 'R1.1' in i[3]] == [['beside_pads']], of('wick'))
            finally:
                run(kc, 'stop', '--discard')


def joins(times, files, misses):
    """Of the schematic alone. `blind`: ERC says nothing either, as there are neither two names nor two outputs on the net."""
    def outputs(on):
        types = [q['type'] for _, q in on]
        return types.count('output') + types.count('power_output') > 1

    def lines(d):
        return {(name, w, text) for level, name, who, text in checks.run(d) if level != 'number' for w in who}
    checks.library.STOCK = ''  # reading KiCad's libraries takes a second each time and tells nothing of nets
    total, rows = collections.Counter(), ('two of all nets', 'two at one part')
    for file in files:
        with open(file) as f:
            raw = json.dumps(json.load(f) | {'board': None})
        d = design.Design(json.loads(raw))
        before = lines(d)
        noise = [l for l in before if l[0] == 'two_in_one']
        print(f'{os.path.basename(file)}: {len(d.nets)} nets, two in one: {len(noise)}' + ''.join(f'\n    {who}: {text}' for _, who, text in noise))
        nets = {n for n, on in d.nets.items() if len(on) > 1}
        at_parts = [ends for p in checks.fitted(d) if len(ends := sorted({q['net'] for q in p['pins']} & nets)) > 1]
        rng = random.Random(1)
        for how in rows:
            count = collections.Counter()
            for _ in range(times):
                # the name that KiCad keeps: a power symbol's or a global label's, else a label's, else the first made from a pin
                one, two = sorted(rng.sample(sorted(nets) if how == rows[0] else rng.choice(at_parts), 2), key=lambda n: (n.startswith('Net-('), n.startswith('/'), n))
                data = json.loads(raw)
                for p in data['parts'].values():
                    for q in p['pins']:
                        q['net'] = one if q['net'] == two else q['net']
                joined = design.Design(data)
                found = any(re.search(rf'(?<![\w/]){re.escape(joined.name(one))}(?![\w])', f'{who} {text}') for _, who, text in lines(joined) - before)
                blind = two.startswith('Net-(') and (outputs(d.nets[one]) or outputs(d.nets[two]) or not outputs(joined.nets[one]))
                for kind in ('all', 'with a supply or ground' if any(design.is_ground(n) or d.supply(n) for n in (one, two)) else 'signals') + ('blind',) * blind:
                    count[kind] += 1
                    count[kind, True] += found
                if misses and not found:
                    print('    missed: ' + ' + '.join(f'{n} ({", ".join(f"{r}.{q["num"]} {q["name"]}" for r, q in d.nets[n][:5])})' for n in (one, two)))
            print(f'  {how}: ' + ', '.join(f'{k} {count[k, True]}/{n}' for k, n in count.items() if isinstance(k, str)), flush=True)
            total.update({(how, k): n for k, n in count.items()})
    for how in rows:
        print(f'{how}, found: ' + ', '.join(f'{k[1]} {100 * total[how, (k[1], True)] / n:.0f} % of {n}' for k, n in total.items() if k[0] == how and isinstance(k[1], str)))


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('--demo', nargs='*', metavar='NAME')
p.add_argument('--keep', metavar='DIR', help='with --demo: put what read.py gave for each demo there as JSON, to try checks on')
p.add_argument('--joins', nargs='+', metavar=('N', 'FILE.json'))
p.add_argument('--misses', action='store_true')
a = p.parse_args()
if a.joins:
    joins(int(a.joins[0]), a.joins[1:], a.misses)
    sys.exit()
if a.demo is None:
    reading(), cases(), on_board(), making(), copper(), currents(), carried(), plugging(), screws(), heat(), rails(), sheets(), shared(), outside(), kept(), cut(), accepted(), tables()
else:
    demos(a.demo)
print(f'{len(failed)} failed' + (': ' + '; '.join(failed) if failed else ''))
sys.exit(bool(failed))
