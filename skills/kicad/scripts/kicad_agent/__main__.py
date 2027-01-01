"""kc: a person's open KiCad, from the command line. Millimetres; parts by reference, pins as U1.3, nets by name."""
import argparse
import atexit
import fnmatch
import glob
import json
import os
import re
import sys
import time
import traceback

from kipy.errors import ApiError, ConnectionError
from kipy.proto.common.types.library_types_pb2 import LibraryType

from . import calllog, children, facts, session as sessions, steer
from .export import KINDS, export
from .look import look, render, view
from .pointing import editors, highlight, show
from .schematic import natural, net_classes_along, sheet_key
from .session import Busy, Problem

p = argparse.ArgumentParser(prog='kc', description=__doc__)
p.add_argument('-p', '--project', help='any file of the project or its directory; default: the one in or above the working '
                                      'directory, else the only one open')
p.add_argument('--wait', type=int, metavar='SECONDS', default=sessions.PATIENCE,
               help='how long to wait for the person when an edit would disturb what they have begun; default: %(default)s. KiCad tells them meanwhile')
p.add_argument('--as', dest='agent', metavar='NAME', default=os.environ.get('KC_AGENT'),
               help='the name of the agent that you are, if several work here: others read it, and `undo` keeps to your steps. Default: $KC_AGENT, else one for all of a session')
commands = p.add_subparsers(dest='command', required=True, metavar='COMMAND')


def command(name, help, *arguments):
    c = commands.add_parser(name, help=help, description=help)
    c.add_argument('-p', '--project', default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    c.add_argument('--wait', type=int, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    c.add_argument('--as', dest='agent', default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    for names, options in arguments:
        if names.startswith('--') and options.get('nargs') == '+':
            options = {'action': 'extend', **options}  # given twice: both, not the last
        c.add_argument(*names.split(), **options)


FLAG = {'action': 'store_true'}
command('status', 'which projects are open where, whose changes are unsaved, and what the person sees')
command('log', 'what the calls of kc, kp, kr and kb took, from the log that stays on this machine ($KC_LOG=0: none is written)',
        ('--since', {'metavar': 'TIME', 'help': 'only those of the last 30m, 8h, 2d'}), ('--by', {'choices': ['command', 'agent'], 'default': 'command'}))
command('start', 'connect to the KiCad that has the project, opening its editors; if none has, start one without a window',
        ('--window', {**FLAG, 'help': "start it with a window, on the person's display"}),
        ('--new', {'metavar': 'DIR/NAME', 'help': 'make this project first, with an empty schematic and board; with --window in a KiCad of its own, beside those that are open'}),
        ('--convert', {**FLAG, 'help': "the person said yes: save a project of an older format in this KiCad's, for good"}))
command('stop', 'end a KiCad without a window; the person\'s, with one, only with --asked', ('--discard', {**FLAG, 'help': 'even with unsaved edits'}),
        ('--asked', {**FLAG, 'help': "the person said to end their KiCad: its editors are closed, then it is ended"}))
command('reload', "after files of the project were changed on disk (git, a script): wait until KiCad has read them, and have it read the project's libraries; without a window it is started anew")
command('selection', 'what the person has selected and highlighted, and what they see')
command('show', 'zoom to things in the person\'s editors, select parts and highlight nets',
        ('targets', {'nargs': '+', 'help': 'U1, U1.3, /SCL'}), ('--no-zoom', FLAG))
command('highlight', 'highlight nets in the person\'s editors, without moving their view', ('nets', {'nargs': '*'}),
        ('--off', FLAG))
command('look', "a PNG: with no argument what the person sees in each editor, else what is around the targets",
        ('targets', {'nargs': '*', 'help': 'U1, U1.3, /SCL'}), ('--sch', {**FLAG, 'help': 'of the schematic (default: the board)'}),
        ('--all', {**FLAG, 'help': 'the whole board or sheet'}), ('--area', {'help': 'x1,y1,x2,y2 in mm'}),
        ('--sheet', {'help': 'page number, name or path'}), ('--side', {'choices': ['front', 'back', 'top', 'bottom', 'left', 'right'],
                    'help': 'front or back copper; with --3d: top (default), bottom, or the edge seen from left, right, front, back'}),
        ('--3d', {**FLAG, 'dest': 'solid', 'help': 'a 3D picture of the board, or around the targets'}),
        ('--rotate', {'help': "with --3d: X,Y,Z degrees; --rotate=-45,0,45 (with the =) is a view from a corner"}), ('--high', {**FLAG, 'help': 'with --3d: shadows, reflections; slow'}),
        ('--layers', {'help': 'F.Cu,In1.Cu,... bottom first, instead of a side\'s'}), ('-o --out', {}),
        ('--width', {'type': int, 'default': 1600, 'help': 'pixels'}))
command('parts', 'every part: reference, value, footprint, place', ('patterns', {'nargs': '*', 'default': ['*'], 'help': "'C*' U2"}))
command('nets', 'every net and its pins', ('patterns', {'nargs': '*', 'default': ['*'], 'help': "SDA '*USB*'"}))
command('describe', 'a part, pin, net or library symbol (Device:LED) in full', ('targets', {'nargs': '+'}))
command('lib', 'library symbols (or footprints) by name', ('pattern', {'help': "part of the name, or a glob: LM358, 'Device:C*'"}), ('--footprints', FLAG))
command('circuit', 'which pins each net joins, as JSON to keep; or what is joined otherwise than it was then, whatever the names of the nets',
        ('--compare', {'metavar': 'FILE', 'help': 'exit code 1 if anything is'}))
SHOW = '--show', {**FLAG, 'help': "put the markers into the person's editor, in place of those there: when they want to see them"}
ACCEPTED = '--accepted', {**FLAG, 'help': 'list also what the person has accepted (excluded in KiCad), else only its number is told'}
command('erc', 'electrical rule check of the open schematic', ('--all', {**FLAG, 'help': 'warnings in full too'}), ACCEPTED, SHOW)
command('drc', 'design rule check of the open board', ('--all', {**FLAG, 'help': 'warnings in full too'}),
        ('--parity', {**FLAG, 'help': 'compare with the schematic too'}), ACCEPTED, SHOW)
command('overlaps', 'texts on a sheet that sit on each other or on a line', ('--sheet', {'help': 'page number, name or path; default: every one'}),
        ('--mine', {'action': 'store_true', 'help': 'only where something is involved that your edits made or changed'}))
command('refill', 'fill all zones anew, as after `sync`; `drc` and `export` do it themselves')
command('sync', 'update the board from the schematic, both as they are open', ('--dry', {**FLAG, 'help': 'only say what would change'}),
        ('--by-reference', {**FLAG, 'help': 'match parts by reference, not by symbol id: after symbols were redrawn'}),
        ('--verbose', {**FLAG, 'help': 'every line KiCad reports, also those about the new parts'}),
        ('--keep', {**FLAG, 'help': "parts that are there keep the board's groups and attributes (position files, BOM, do not place), not the symbols'"}),
        ('--anew', {**FLAG, 'help': 'delete and add anew footprints of the same reference and footprint, not refuse'}))
command('update', 'bring placed symbols and footprints up to the version in their libraries; without parts and --all only tell which differ',
        ('parts', {'nargs': '*', 'help': "U1 'C*': all units, symbol and footprint"}), ('--all', {**FLAG, 'help': 'update every part that differs from its library: this changes the documents (--dry only tells)'}),
        ('--symbols', {**FLAG, 'help': 'only in the schematic'}), ('--footprints', {**FLAG, 'help': 'only on the board'}),
        ('--dry', {**FLAG, 'help': 'only say what would change'}),
        ('--fields', {'nargs': '+', 'default': [], 'metavar': 'FIELD', 'help': "take the library's text for these even if it was changed here: Footprint Datasheet Value"}),
        ('--texts', {**FLAG, 'help': 'texts placed, sized and shown as in the library'}),
        ('--attributes', {**FLAG, 'help': 'not in BOM, not on board, do not populate and the like as in the library'}),
        ('--overrides', {**FLAG, 'help': "footprints: clearances, mask, paste and thermal settings of the library instead of the board's own; symbols: its pin maps"}),
        ('--keep-models', {**FLAG, 'help': "leave the board's 3D models"}),
        ('--anyway', {**FLAG, 'help': 'also symbols whose pins come off their wires or onto others, and footprints whose tracks come off their pads'}))
command('annotate', 'numbers for the parts that have none (R?), in every use of their sheet; a number that is there stays',
        ('sheets', {'nargs': '*', 'metavar': 'SHEET', 'help': 'page number, name or path; default: all'}),
        ('--by-use', {'nargs': '?', 'type': int, 'const': 100, 'default': 0, 'metavar': 'STEP', 'help': 'sheets used several times: C314 in the third use is what C14 is in the numbered one; 1000: C3014'}),
        ('--pages', {**FLAG, 'help': 'instead: a page number of its own for each sheet that has that of another'}),
        ('--dry', {**FLAG, 'help': 'only say what would be'}))
command('rename', 'give a net another name: its labels on every sheet, and on the board', ('old', {}), ('new', {}))
command('route', 'plan tracks for open lines, all at once: numbers, a rule check and a picture. Only --apply changes the open board',
        ('nets', {'nargs': '*', 'help': "'SPI_*' CLK"}), ('--at', {'nargs': '+', 'default': [], 'help': 'the nets of these parts or pads: U3 U4.7'}),
        ('--area', {'help': 'x1,y1,x2,y2 in mm: the nets with a pad in there'}), ('--all', {**FLAG, 'help': 'all that is open'}),
        ('--inside', {**FLAG, 'help': 'no new copper outside of --area'}),
        ('--again', {**FLAG, 'help': 'take up what these nets have, but for what is locked or grouped, and lay them anew'}),
        ('--leave', {'nargs': '+', 'default': [], 'metavar': 'NET|X1,Y1,X2,Y2', 'help': 'with --again and --may-move: the tracks of these nets, or that reach into these boxes, stay as they are'}),
        ('--may-move', {'nargs': '+', 'default': [], 'metavar': 'NET', 'help': 'nets that may be laid another way if the room is needed'}),
        ('--keep-off', {'nargs': '+', 'default': [], 'metavar': 'X1,Y1,X2,Y2[:LAYER[:tracks]]', 'help': 'boxes in mm where no new track or via goes; with :In2.Cu,B.Cu on these layers only; with :In2.Cu:tracks vias may'}),
        ('--spare', {'nargs': '+', 'default': [], 'metavar': 'NET[=TIMES]', 'help': 'filled copper of these nets carries current: a mm of track in it costs so many (4)'}),
        ('--pairs', {**FLAG, 'help': 'open differential pairs too, side by side; without this they are named and left alone'}),
        ('--bundle', {'nargs': '+', 'default': [], 'metavar': 'NETS', 'help': "'TX*' 'RXD?,RXC': each a bus from one row of pads to another, in the same order at both: side by side on one layer, before all else"}),
        ('--gap', {'type': float, 'metavar': 'MM', 'help': 'between the lines of a --bundle where there is room; default: twice their width'}),
        ('--single', {'nargs': '+', 'default': [], 'metavar': 'NET', 'help': 'nets named like a differential pair that are none (VIN+ VIN-)'}),
        ('--width', {'nargs': '+', 'default': [], 'metavar': 'NET=MM', 'help': "'+5V=0.8', if the rules allow it"}),
        ('--apart', {'nargs': '+', 'default': [], 'metavar': 'NET,NET=MM', 'help': "'SW_*,ADC_*=1.0': farther from each other than the rules ask, where there is room"}),
        ('--match', {'nargs': '+', 'default': [], 'metavar': 'NET,NET=MM', 'help': "'DQ*,DQS=0.5': one length within so many mm, by meanders"}),
        ('--far', {**FLAG, 'help': 'lay also lines that go more than ten times their straight way, and 30 mm farther; without this they are left open and told'}),
        ('--from', {'dest': 'start', 'metavar': 'PLAN', 'help': 'begin with what this plan laid, for its nets or those named: what still fits stays, but for nets that cut --spare; the rest is laid anew'}),
        ('--no-keep-room', {**FLAG, 'help': "don't look whether open pads of nets with a zone still have room for their vias: quicker"}),
        ('--swap', {'nargs': '+', 'default': [], 'metavar': 'PART[:NETS][=PADS]', 'help': "the nets to lay may exchange their pads of this part, as an FPGA's balls: 'U3', 'U3:LED*=A2,B*' (and take these pads). The plan has the list"}),
        ('--fix', {'nargs': '+', 'default': [], 'metavar': 'NET|PAD', 'help': 'with --swap: nets that keep their pads, pads that keep their nets'}),
        ('--plug', {'nargs': '+', 'default': [], 'metavar': 'NET', 'help': "with --swap: nets whose pads there get a via each before all else; default: those with a zone on another layer"}),
        ('--series', {'nargs': '+', 'default': [], 'metavar': 'PART', 'help': "with --swap: 'R6*', parts of two pads between such a pad and its line, which the plan puts beside the part"}),
        ('--planes', {'help': "In1.Cu,In2.Cu: layers without tracks; 'none'. Default: inner layers that zones fill for the most part, or that the board declares as power planes"}),
        ('--cost', {'nargs': '+', 'default': [], 'metavar': 'WHAT=TIMES', 'help': 'In2.Cu=3 via=2: how much dearer than usual'}),
        ('--prefer', {'nargs': '+', 'default': [], 'metavar': 'LAYER=h|v', 'help': 'F.Cu=h B.Cu=v: direction of most tracks on a layer'}),
        ('--seconds', {'type': int, 'default': 90, 'help': 'for the search, at most; reading a large board and the checks come on top'}),
        ('--threads', {'type': int, 'help': 'default: half of the CPUs this may use'}),
        ('--apply', {'metavar': 'N', 'help': 'put this plan on the open board, as one undo step, if it still fits there'}),
        ('--anyway', {**FLAG, 'help': 'with --apply: also a plan that leaves lines open which are joined now'}),
        ('--plans', {**FLAG, 'help': 'list the plans there are; they go after a day'}), ('--drop', {'metavar': 'N', 'help': "remove a plan, or 'all'"}))
command('fanout', 'lead all open pins of a part out together, each by a short track to a via or on its own layer. A plan like those of `route`; only --apply changes the open board',
        ('part', {'nargs': '?', 'help': 'U3'}), ('--nets', {'nargs': '+', 'default': [], 'metavar': 'NET', 'help': 'only the pins of these'}),
        ('--track', {'type': float, 'metavar': 'MM', 'help': 'width; default: that of the net class'}),
        ('--via', {'metavar': 'MM/MM', 'help': '0.45/0.25: diameter and drill; default: those of the net class'}),
        ('--gap', {'type': float, 'metavar': 'MM', 'help': 'for pins that find no way: try what this distance to other nets would do, though the rules do not allow it. Nothing is laid so'}),
        ('--may-move', {'nargs': '+', 'default': [], 'metavar': 'NET', 'help': 'stitching vias of these nets (GND) give way to pins that find none otherwise, and are put again beside'}),
        ('--keep-off', {'nargs': '+', 'default': [], 'metavar': 'X1,Y1,X2,Y2[:LAYER]', 'help': 'as with `route`'}),
        ('--planes', {'help': 'as with `route`'}), ('--cost', {'nargs': '+', 'default': [], 'metavar': 'WHAT=TIMES', 'help': 'as with `route`'}),
        ('--prefer', {'nargs': '+', 'default': [], 'metavar': 'LAYER=h|v', 'help': 'as with `route`'}),
        ('--seconds', {'type': int, 'default': 30, 'help': 'for the search, at most'}), ('--threads', {'type': int, 'help': 'default: half of the CPUs this may use'}),
        ('--apply', {'metavar': 'N', 'help': 'put this plan on the open board, as one undo step, if it still fits there'}),
        ('--anyway', {**FLAG, 'help': 'with --apply: as with `route`'}))
command('widen', 'plan wider tracks: they slide apart where there is room, then get as wide as leaves them some room. A plan like those of `route`; only --apply changes the open board',
        ('nets', {'nargs': '*', 'help': "'SPI_*' CLK, or a net class; default: all"}),
        ('--width', {'nargs': '+', 'default': [], 'metavar': 'NET=MM,MM', 'help': "'+5V=0.5,0.8': the widths to try for these nets or this net class. Default: usual ones up to twice what the net class says, or the track has"}),
        ('--max', {'type': float, 'metavar': 'MM', 'help': 'no wider than this'}),
        ('--apart', {'type': float, 'default': 0.1, 'metavar': 'MM', 'help': 'get wider only where so much more than the rules ask stays free; default: %(default)s. 0: as far as the rules allow'}),
        ('--no-move', {**FLAG, 'help': 'every track stays where it is and only gets wider'}),
        ('--leave', {'nargs': '+', 'default': [], 'metavar': 'NET', 'help': 'nets or net classes that stay as they are'}),
        ('--also', {'nargs': '+', 'default': [], 'metavar': 'NET', 'help': 'nets or net classes that would be left out, as pairs and those for an impedance are, but may change'}),
        ('--apply', {'metavar': 'N', 'help': 'put this plan on the open board, as one undo step, if it still fits there'}),
        ('--anyway', {**FLAG, 'help': 'with --apply: as with `route`'}))
command('exits', 'plan tracks that leave their pads over the end, not through the gap to the pad beside: only where one of another net is near. A plan like those of `route`; only --apply changes the open board',
        ('nets', {'nargs': '*', 'help': "U3 'SPI_*': parts or nets; default: all"}),
        ('--leave', {'nargs': '+', 'default': [], 'metavar': 'NET', 'help': 'nets that stay as they are'}),
        ('--apply', {'metavar': 'N', 'help': 'put this plan on the open board, as one undo step, if it still fits there'}),
        ('--anyway', {**FLAG, 'help': 'with --apply: as with `route`'}))
command('teardrops', "plan teardrops on vias and pads, or take them off: what KiCad's rule check has something against stays without. A plan like those of `route`; only --apply changes the open board",
        ('which', {'nargs': '*', 'metavar': 'WHAT', 'help': "U3 J1.4 'SPI_*' 12.5,40: parts, pads, nets, or the via or pad at a place; default: all"}),
        ('--area', {'help': 'x1,y1,x2,y2 in mm: only what lies in there'}),
        ('--only', {'nargs': '+', 'default': [], 'choices': ['vias', 'holes', 'smd'], 'help': 'of those: vias, pads with a hole, SMD pads'}),
        ('--leave', {'nargs': '+', 'default': [], 'metavar': 'WHAT', 'help': 'what stays as it is: as above, or boxes x1,y1,x2,y2'}),
        ('--off', {**FLAG, 'help': 'take the teardrops off'}),
        ('--size', {'metavar': 'LENGTH,WIDTH', 'help': "in percent of the pad or via, for those that have some too; default: the board setup's (50,100), and what has some keeps its own"}),
        ('--curved', {**FLAG, 'help': 'with curved edges, for those that have some too'}),
        ('--apply', {'metavar': 'N', 'help': 'put this plan on the open board, as one undo step, if it still fits there'}),
        ('--anyway', {**FLAG, 'help': 'with --apply: as with `route`'}))
command('place', 'plan places for parts: roles from the netlist, routed as a proof, a picture. Only --apply changes the open board',
        ('parts', {'nargs': '*', 'help': "'C*' R7 U2"}), ('--at', {'nargs': '+', 'default': [], 'metavar': 'PART', 'help': 'the parts that belong to these, by the netlist: U3'}),
        ('--new', {**FLAG, 'help': 'those that lie beside the board, as after `kc sync`'}),
        ('--area', {'help': 'x1,y1,x2,y2 in mm: the parts stay in there; without other parts named: those that lie wholly in there, but for connectors, switches and test points'}),
        ('--keep-free', {'nargs': '+', 'default': [], 'metavar': 'X1,Y1,X2,Y2', 'help': 'boxes in mm where none of the parts goes, on either side: a strip for the tracks to come'}),
        ('--fix', {'nargs': '+', 'default': [], 'metavar': 'PART', 'help': "of those, these stay: 'MK*'. Locked and grouped ones do anyway"}),
        ('--near', {'nargs': '+', 'default': [], 'metavar': 'PART=PAD', 'help': 'C5=U3.7: belongs there, whatever the netlist says'}),
        ('--turn', {'nargs': '+', 'default': [], 'metavar': 'PART[.PAD][=STEP]', 'help': "'MK*' MIC1.3=45: these keep their place, the origin or that pad, and may turn, in steps of 90 (or 45, 15) degrees; what belongs to them goes along"}),
        ('--anew', {**FLAG, 'help': 'place from nothing, without regard to how the parts lie now: else what lies there is mended, unless that leaves more lines open'}),
        ('--unroute', {**FLAG, 'help': 'take up the tracks and vias that lead to those of these parts that move, and to nothing else'}),
        ('--seconds', {'type': int, 'default': 60, 'help': 'for the search'}), ('--routing', {'type': int, 'default': 30, 'help': 'seconds, at most, for the proof by the router'}),
        ('--threads', {'type': int, 'help': 'default: half of the CPUs this may use'}),
        ('--apply', {'metavar': 'N', 'help': 'put the parts of this plan there on the open board, as one undo step'}), ('--but', {'nargs': '+', 'default': [], 'metavar': 'PART', 'help': 'with --apply: all but these; tried on a copy first'}),
        ('--steps', {'nargs': '?', 'type': float, 'const': 1.0, 'metavar': 'SECONDS', 'help': 'with --apply: a chip with its small parts at a time, each an undo step, a pause (1 s) between, for a person who watches; it stops when they take part, and goes on where it was if called again'}),
        ('--follow', {**FLAG, 'help': 'with --steps: their view goes along'}),
        ('--back', {'metavar': 'N', 'help': 'the reverse of --apply N, also without a window, where there is no undo: parts, texts, and the tracks it took up'}),
        ('--show', {'metavar': 'N', 'help': 'the places of this plan as text: from, to, and what for'}),
        ('--measure', {**FLAG, 'help': 'the placement as it lies, in seconds: length of the lines, crossings, and which parts would shorten them most elsewhere; --fix: those that have to stay. Changes nothing'}),
        ('--where', {'metavar': 'PART', 'help': 'free places for this part with what belongs to it, by the length of its lines, to choose from. Changes nothing'}),
        ('--picture', {**FLAG, 'help': 'with --where: a picture with the places numbered'}),
        ('--plans', {**FLAG, 'help': 'list the plans there are; they go after a day'}), ('--drop', {'metavar': 'N', 'help': "remove a plan, or 'all'"}))
command('steer', 'a word to a `kc route` that is searching, heard between two of its rounds', ('words', {'nargs': '+', 'metavar': 'WORD', 'help': steer.HOW}),
        ('--plan', {'metavar': 'N', 'help': 'which, if several are at work'}))
BLOCK = '--block', {**FLAG, 'help': 'of a `kc py` with several edit blocks the last one only'}
command('undo', 'take back what the last `kc` command that changed something did; again: the one before', BLOCK)
command('redo', 'the reverse of undo', BLOCK)
command('save', 'write the open documents to their files, if their KiCad does not do so by itself', ('--asked', {**FLAG, 'help': 'the person said to save'}))
command('export', 'files from the open documents: ' + ', '.join(KINDS), ('kinds', {'nargs': '+', 'choices': KINDS}),
        ('-o --out', {'required': True}), ('--variant', {'help': "the design variant, or 'default'; without it the one that is shown"}),
        ('--fields', {'default': 'Reference,Value,Footprint,${QUANTITY}', 'help': 'columns of the BOM, as the symbols name them: add LCSC, MPN or whatever holds the order numbers'}))
command('py', 'run Python with sch, pcb, session, show, look and describe at hand; from standard input by default',
        ('--minutes', {'type': float, 'default': 30, 'metavar': 'N', 'help': 'end it after so long (30), between two edits, not counting what it waited for the person; 0: never'}),
        ('file', {'nargs': '?', 'default': '-'}), ('arguments', {'nargs': argparse.REMAINDER}))


def matches(name, patterns):
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def bindings_for(clients):
    """Starts `kc` again with the bindings of the KiCad there if it is of another install than PREFIX, and none of PREFIX is."""
    installs = [i for i in map(sessions.install_of, clients) if i]
    if installs and os.path.realpath(sessions.PREFIX) not in installs:
        kc = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'kc')
        os.execve(kc, [kc, *sys.argv[1:]], dict(os.environ, KICAD_AGENT_PREFIX=installs[0]))


def run(a):
    sessions.PATIENCE = a.wait
    sessions.AGENT = a.agent
    if a.agent and not re.fullmatch(r'[\w.:@/-][\w .:@/-]{0,39}', a.agent):
        raise Problem(f'{a.agent!r} is no name for an agent: letters, digits, spaces and .:@/-_, 40 at most')
    calllog.note(agent=sessions.me())
    if a.command == 'log':
        if a.since and not (m := re.fullmatch(r'(\d+(?:\.\d+)?)([mhd])', a.since)):
            raise Problem(f'--since {a.since!r}: write 30m, 8h or 2d')
        since = time.time() - float(m[1]) * {'m': 60, 'h': 3600, 'd': 86400}[m[2]] if a.since else 0
        print('\n'.join(calllog.table(calllog.read(since), a.by)))
        return 0
    if a.command == 'status':
        bindings_for([client for _, client, _ in sessions.running(0)])
        print('\n'.join(sessions.state(sessions.find_project(a.project))))
        return 0
    if a.command == 'stop':
        sessions.stop(a.project, a.discard, a.asked)
        return 0
    if a.command == 'reload':
        bindings_for([sessions.connect(a.project).client])
        print('\n'.join(sessions.reload(a.project)))
        return 0
    if a.command == 'start' and a.new:
        a.project = sessions.create(a.new).project
        if a.window:  # one with a window can't make it
            sessions.stop(a.project)
    s = sessions.start(a.project, a.window) if a.command == 'start' else sessions.connect(a.project)
    calllog.note(project=s.project)
    bindings_for([s.client])
    sessions.at_work(s.project, a.command)
    atexit.register(sessions.at_work, s.project, a.command, done=True)
    atexit.register(sessions.announce(s, a.command, bool(getattr(a, 'apply', None))))
    atexit.register(s.remember)  # however the command ends; one that is killed leaves no note
    if a.command == 'start':
        print(f'{s.project}: {"a KiCad without a window" if s.headless else "in the open KiCad"}')
        for d in s.documents():
            if d.read_only() and a.convert:
                d.convert()
                print(f"{d.name}: converted to this KiCad's format")
            elif d.read_only():
                print(f"{d.name}: read-only, in an older format than this KiCad's. Editing it needs converting, which only the person decides: ask them")
            elif a.convert:
                print(f"{d.name}: nothing to convert, it is in this KiCad's format")
    elif a.command == 'selection':
        print('\n'.join(facts.selection(s)))
    elif a.command == 'show':
        print('\n'.join(show(s, a.targets, not a.no_zoom)))
    elif a.command == 'highlight':
        if not a.nets and not a.off:
            raise Problem('name nets, or --off')
        print('\n'.join(highlight(s, a.nets)) or 'nothing is highlighted')
    elif a.command == 'look':
        area = tuple(map(float, a.area.split(','))) if a.area else None
        if a.solid:
            if a.sch or a.sheet or a.layers:
                raise Problem('--3d is a picture of the board: no --sch, --sheet or --layers')
            path, what = render(s.pcb, a.targets, area, a.side or 'top', a.rotate, a.high, a.out, a.width)
            print(f'{path}\n{what}')
            taken = []
        elif a.rotate or a.high or a.side in ('left', 'right'):
            raise Problem('--rotate, --high and --side left or right are of the 3D picture: --3d')
        elif s.headless or a.targets or area or a.all or a.sheet or a.layers or a.side in ('back', 'bottom'):
            side = 'back' if a.side in ('back', 'bottom') else 'front'
            taken = [look(s.sch if a.sch or a.sheet else s.pcb, a.targets, area, a.sheet, a.layers.split(',') if a.layers else None, side, a.out, a.width)]
        else:
            shown = [d for d in editors(s) if d.name == 'schematic' or not a.sch]
            if a.out and len(shown) > 1:
                raise Problem('-o takes one picture: --sch, or --all for the whole board')
            taken = [view(d, a.out) for d in shown]
        for path, area, scale, what in taken:
            print(f'{path}\n{what}; x {area[0]:.2f}..{area[2]:.2f}, y {area[1]:.2f}..{area[3]:.2f} mm, {scale:.2f} pixels per mm')
    elif a.command == 'parts':
        board = {p.ref: p for p in s.pcb.parts()} if facts.has_board(s) else {}
        rows, shown, on_sheets = {}, False, s.sch.on_sheets()
        for q in s.sch.parts():
            rows.setdefault(q.ref, [q.value, q.footprint, f'sheet {q.sheet.page_number}' + (' DNP' if q.item.attributes.do_not_populate else '') +
                                    ''.join(f' (design variant {v})' for v in q.variants()) +
                                    ''.join(f' (its sheet: {w})' for w in on_sheets[sheet_key(q.sheet)])])
        for ref in sorted({*rows, *board}, key=natural):
            if matches(ref, a.patterns):
                shown = True
                value, footprint, where = rows.get(ref) or [board[ref].value, board[ref].lib, 'not in the schematic']
                b = board.get(ref)
                place = f'{b.at[0]:g},{b.at[1]:g} {b.angle:g}° {b.side}' if b else 'not on the board'
                print(f'{ref}  {value}  {footprint or "-"}  {where}  {place}')
        if not shown:
            print('none')
    elif a.command == 'nets':
        shown = False
        for net, pins in sorted(s.sch.net_pins().items(), key=lambda i: natural(i[0] or '')):
            if net and not net.startswith('unconnected-') and (matches(net, a.patterns) or matches(net.split('/')[-1], a.patterns)):
                shown = True
                print(f'{net}: {facts.names(sorted(map(str, pins), key=natural), 30)}')
        if not shown:
            print('none')
    elif a.command == 'describe':
        for t in a.targets:
            print('\n'.join(facts.describe(s, t)))
    elif a.command == 'lib':
        libraries = s.libraries('footprint' if a.footprints else 'symbol')
        nickname, colon, name = a.pattern.lower().rpartition(':')
        some = [l for l in libraries if fnmatch.fnmatch(l.lower(), nickname)] if colon else []
        if colon and not some:
            raise Problem(f'no library {nickname!r}; there are: ' + facts.names(libraries, 300))
        kind = LibraryType.LT_FOOTPRINT if a.footprints else LibraryType.LT_SYMBOL
        if not some:  # those named are loaded as they are asked for
            if s.headless:  # with a window KiCad loads them itself
                s.client.load_all_libraries(kind)
            s.client.wait_for_libraries(kind, timeout_s=300)
        found = [f'{i.library}:{i.name}' for i in s.client.get_library_items(kind, some)
                 if fnmatch.fnmatch(i.name.lower() if colon else f'{i.library}:{i.name}'.lower(), name if colon and glob.has_magic(name) else f'*{name}*')]
        print('\n'.join(found[:60]) + (f'\n... {len(found)} in all' if len(found) > 60 else '') if found else 'none')
    elif a.command in ('erc', 'drc'):
        document = s.sch if a.command == 'erc' else s.pcb
        markers, told = (document.erc(a.show), []) if a.command == 'erc' else document.drc(a.parity, a.show)
        markers, accepted = [m for m in markers if not m.excluded], [m for m in markers if m.excluded]
        lines, errors = facts.violations(document, markers, a.all)
        if a.command == 'drc':
            lines = facts.cut_off(document, markers) + lines
        if a.accepted and accepted:
            lines += ['accepted by the person:', *(f'  {l}' for l in facts.violations(document, accepted, True)[0])]
        left = a.show and document.markers_told()
        print('\n'.join(told + [f'{a.command.upper()}{document.showing()}: {errors} errors, {len(markers) - errors} warnings' +
                                f'; {len(accepted)} more accepted by the person' * bool(accepted) + ' (--accepted lists them)' * bool(accepted and not a.accepted)] +
                        lines + [left] * bool(left)))
        return 1 if errors else 0
    elif a.command == 'circuit':
        if a.compare:
            with open(a.compare) as f:
                before = {frozenset(pins): net for net, pins in json.load(f)}
            lines = s.sch.compare(before)
            print('\n'.join(lines) or f'the same circuit: {len(before)} nets')
            return 1 if lines else 0
        print(json.dumps(sorted([net, sorted(pins, key=natural)] for pins, net in s.sch.circuit().items()), indent=0))
    elif a.command == 'overlaps':
        mine = s.steps.mine() if a.mine else None
        for sheet in [s.sch.sheet(a.sheet)] if a.sheet else [x[3] for x in s.sch.sheets()]:
            print(f'sheet {sheet.page_number} {sheet.name!r}:' + (''.join('\n  ' + l for l in facts.overlaps(s.sch, sheet, mine)) or ' nothing'))
    elif a.command == 'annotate':
        if a.pages:
            lines = s.sch.number_pages(a.dry)
            if a.dry or not lines:  # else the edit has told them
                print('\n'.join(lines) or 'each sheet has a page number of its own')
        else:
            s.sch.annotate(*a.sheets, by_use=a.by_use, dry=a.dry)
    elif a.command == 'refill':
        print('filled anew' if s.pcb.refill() else 'all zones are up to date')
    elif a.command == 'sync':
        library = s.pcb.in_library(s.pcb.parts())  # before: KiCad then has the libraries, and need not load all of them within the update
        changes, new, failed = s.pcb.sync(a.dry, a.by_reference, a.verbose, a.anew, a.keep)
        print('\n'.join(changes) or 'the board has it all already')
        if stale := s.pcb.differing(library):
            print(f'their footprints differ from the library now, which this leaves as they are: {facts.names(stale)}. `kc update --footprints` tells how')
        if new:
            print(f'new on the board, to be placed: {" ".join(new)}')
        if failed:  # last, where it is seen
            print(f'NOT DONE, {"this would fail" if a.dry else "the board is not up to date"}: ' + '; '.join(failed) + '. Mend that, then `kc sync` again')
            return 1
    elif a.command == 'update':
        from .update import update
        both = a.symbols == a.footprints
        lines, good = update(s, a.parts, a.all, a.symbols or both, a.footprints or both, a.dry, a.fields, a.texts, a.attributes, a.overrides, a.keep_models, a.anyway)
        print('\n'.join(lines), end='\n' * bool(lines))
        return 0 if good else 1
    elif a.command == 'route':
        from . import route  # needs a KiCad that has what it asks for
        if a.drop:
            route.dropped(s.project, a.drop)
        elif a.apply:
            from .apply import apply
            return 0 if apply(s, a.apply, a.anyway) else 1
        else:
            a.line = sys.argv[1:]
            print('\n'.join(route.listed(s.project) if a.plans else route.plan(s, a)))
    elif a.command == 'fanout':
        from . import fanout, route
        if a.apply:
            from .apply import apply
            return 0 if apply(s, a.apply, a.anyway) else 1
        if not a.part:
            raise Problem('say which part: `kc fanout U3`')
        a.line = sys.argv[1:]
        print('\n'.join(route.plan(s, a, fanout.fan)))
    elif a.command == 'widen':
        from . import widen
        if a.apply:
            from .apply import apply
            return 0 if apply(s, a.apply, a.anyway) else 1
        a.line = sys.argv[1:]
        print('\n'.join(widen.plan(s, a)))
    elif a.command == 'exits':
        from . import exits
        if a.apply:
            from .apply import apply
            return 0 if apply(s, a.apply, a.anyway) else 1
        a.line = sys.argv[1:]
        print('\n'.join(exits.plan(s, a)))
    elif a.command == 'teardrops':
        from . import teardrops
        if a.apply:
            from .apply import apply
            return 0 if apply(s, a.apply, a.anyway) else 1
        a.line = sys.argv[1:]
        print('\n'.join(teardrops.plan(s, a)))
    elif a.command == 'steer':
        print('\n'.join(steer.steer(s, a.words, a.plan)))
    elif a.command == 'place':
        from . import place, route
        if a.measure or a.where:
            from . import where
            print('\n'.join(where.measure(s.pcb, a.fix) if a.measure else where.offered(s, a.where, a.picture)))
        elif a.drop:
            route.dropped(s.project, a.drop, place.ROOT)
        elif a.apply:
            return 0 if place.apply(s, a.apply, a.but, pause=a.steps, view=a.follow) else 1
        elif a.back:
            place.apply(s, a.back, back=True)
        elif a.show:
            print('\n'.join(place.shown(s, a.show)))
        else:
            a.line = sys.argv[1:]
            print('\n'.join(route.listed(s.project, place.ROOT) if a.plans else place.plan(s, a)))
    elif a.command == 'rename':
        # a pad that no pin has is told each time and is no change
        ahead = facts.has_board(s) and [l for l in s.pcb.sync(dry_run=True)[0] if not l.startswith('No net found for component')]
        old = s.sch.net(a.old)
        with s.sch.edit(f'Rename net {old} to {a.new}') as e:
            e.rename_net(old, a.new)
            e.changes += net_classes_along(s.sch.api.get_project(), e.renamed)
        if ahead:
            print('NOT renamed on the board: other changes of the schematic wait to go there too, see `kc sync --dry`. `kc sync` brings them all '
                  'and the new name: do it if they are yours, else ask the person')
        elif facts.has_board(s):
            known = 'Add net', 'Removed unused net', 'Reconnected', 'No net found for component', 'net class lost'  # told by the edit above
            lines = [l for l in s.pcb.sync()[0] if not l.startswith(known)]
            print('\n'.join('board: ' + l for l in ['renamed there too', *lines]))
    elif a.command in ('undo', 'redo'):
        print('\n'.join(s.steps.undo(a.command == 'redo', a.block)))
    elif a.command == 'save':
        for d in s.opened():
            print(f'{d.name}: {"saved" if d.save(a.asked) else "nothing to save"}')
    elif a.command == 'export':
        if any(d.modified() for d in s.documents()):
            print('(with unsaved edits: these files are ahead of the ones on disk)', file=sys.stderr)
        print('\n'.join(export(s, a.kinds, a.out, a.fields.split(','), a.variant)))
    elif a.command == 'py':
        if a.file != '-' and not os.path.exists(a.file):
            raise Problem(f'no file {a.file}')
        source = sys.stdin.read() if a.file == '-' else open(a.file).read()
        names = {'session': s, 'Problem': Problem, 'Busy': Busy, '__name__': '__main__',
                 'show': lambda *t, **o: show(s, t, **o), 'look': look,
                 'describe': lambda t: print('\n'.join(facts.describe(s, t))), **{('sch' if d.name == 'schematic' else 'pcb'): d for d in s.documents()}}
        sys.argv = [a.file, *a.arguments]
        s.blocks = True
        script = 'stdin' if a.file == '-' else a.file
        done = lambda: f'{len(s.made)} edit block{"s" * (len(s.made) != 1)} done' + (f', the last {s.made[-1]!r}' if s.made else '')
        line = lambda frames: next((f'line {n}' for f, n in frames if f.f_code.co_filename == script), 'no line of it')
        ended = lambda frames: (f'{script}, {line(frames)}: ended after {a.minutes:g} min, the limit of `kc py` (`--minutes N` for long work). {done()}. Nothing is half done: a '
                                'block that was not finished was not sent' + ('' if s.headless or not s.made else '. `kc undo` takes back all of them, `--block` the last'))

        def tell(minutes, frame):
            print(f'(kc py: {minutes:.0f} min, at {line(traceback.walk_stack(frame))}; {done()})', file=sys.stderr, flush=True)

        def give_up(frame):
            print(f'kc: {ended(traceback.walk_stack(frame))}', file=sys.stderr)
            atexit._run_exitfuncs()
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(1)

        try:
            with sessions.limited(a.minutes, tell, give_up):
                exec(compile(source, script, 'exec'), names)
        except SystemExit:
            raise
        except sessions.TooLong as error:
            raise Problem(ended(reversed([*traceback.walk_tb(error.__traceback__)]))) from None
        except Exception as error:
            frames = traceback.extract_tb(error.__traceback__)
            lines = [f.lineno for f in frames if f.filename == script]
            if isinstance(error, (Problem, Busy, ApiError, ConnectionError)):
                raise Problem(f'{script}, line {lines[-1]}: {error}') from None
            # Of a mistake in the script its own lines; all of it if it went wrong further in
            inner = frames[-1].filename != script and not isinstance(error, TypeError)
            told = traceback.TracebackException.from_exception(error)
            told.stack = traceback.StackSummary.from_list(f for f in frames[1:] if inner or f.filename == script)
            print(''.join(told.format()), end='', file=sys.stderr)
            return 1
    return 0


try:
    with children.end_by_signals():
        a = p.parse_args()
        sys.exit(run(a) if a.command == 'log' else calllog.logged('kc', lambda: run(a)))
except (Problem, Busy, ApiError, ConnectionError) as error:
    sys.exit(f'kc: {error}')
except (KeyboardInterrupt, SystemExit):
    if not children.State.ending:
        raise
    print(children.said(children.State.ending), file=sys.stderr)
    sys.exit(128 + children.State.ending)
