#!/usr/bin/env python3
"""Draws the diagrams into ../images: python3 docs/internals/figures/diagrams.py. Look at each after a change."""
import os

from draw import BLUE, GREEN, GREY, ORANGE, PURPLE, RED, SOFT, Drawing

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'images')


def save(d, name, title):
    d.save(os.path.normpath(f'{OUT}/{name}.svg'), title)


def harness():
    d = Drawing(1000, 470)
    d.frame(24, 24, 240, 422, 'Agent (any harness)', ORANGE)
    skill = d.box(44, 62, 200, 'SKILL.md', ['12 KB; references', 'read when needed'], ORANGE)
    shell = d.box(44, 190, 200, 'Shell tool', ['kc route ..., kc drc', 'kc py <<EOF ...'], ORANGE)
    look = d.box(44, 330, 200, 'Read tool', ['pictures: plan.png,', 'kc look'], ORANGE)
    d.arrow(skill.bottom, shell.top, color=ORANGE)
    kc = d.box(330, 190, 180, 'kc', ['a process per call', 'text out'], GREY)
    d.arrow(shell.right, kc.left, both=True)
    d.frame(580, 24, 396, 170, "The person's KiCad", BLUE)
    doc = d.box(600, 72, 170, 'Open document', ['the only truth'], BLUE)
    you = d.box(790, 72, 166, 'The person', ['edits, selects, undoes'], GREEN)
    d.arrow(you.left, doc.right, color=GREEN)
    d.arrow((510, 212), (550, 212), (550, 105), doc.left, both=True, color=BLUE)
    d.text(600, 172, 'socket: read, ApplyEdits, GetChangesSince', 13.5, SOFT)
    d.frame(580, 222, 396, 108, 'For planning, thrown away after', GREY)
    copy = d.box(600, 260, 170, 'KiCad, no window', color=BLUE)
    search = d.box(790, 260, 166, 'router, placer', color=GREY)
    d.arrow((510, 236), (550, 236), (550, 280), copy.left, both=True)
    d.arrow(copy.right, search.left, both=True)
    disk = d.box(330, 360, 626, '$TMPDIR: plan 7', ['plan.json  edits.pb  plan.png  snapshot0  result0  router0.1.log'], PURPLE)
    d.arrow((420, kc.bottom[1]), (420, 360), color=PURPLE)
    d.arrow((330, 380), (244, 380), color=PURPLE)
    save(d, 'harness', 'What runs where: the agent, kc, KiCad, copies and plans')


def router():
    d = Drawing(1000, 330)
    a = d.box(24, 40, 170, 'Snapshot', ['grid, who may be', 'where, by class'], PURPLE)
    b = d.box(234, 40, 170, 'Round 1', ['every net alone,', 'overlaps allowed'], GREY)
    c = d.box(444, 40, 250, 'Rounds 2 ...', ['nets that clash are laid again;', 'clashing costs more each time'], ORANGE)
    e = d.box(734, 40, 242, 'Legal', ['who still clashes is lifted, the', 'worst first, laid where room is'], RED)
    f = d.box(734, 200, 242, 'Polish', ['each net once more, others', 'fixed: shorter, fewer bends'], GREY)
    g = d.box(444, 200, 250, 'Tidy, to the end of the time', ['a net pushes others away; stands', 'if all together it is better'], ORANGE)
    h = d.box(24, 200, 380, 'Result', ['track, via; for each line left open: where it was', 'stuck, whether any way exists, who took the room'], PURPLE)
    d.arrow(a.right, b.left), d.arrow(b.right, c.left), d.arrow(c.right, e.left), d.arrow(e.bottom, f.top), d.arrow(f.left, g.right), d.arrow(g.left, h.right)
    save(d, 'router', 'The stages of the router')


def placer():
    d = Drawing(1000, 330)
    a = d.box(24, 40, 210, 'Roles', ['from the netlist: C7', 'decouples U3.4, at most', '3 mm from that pin'], PURPLE)
    b = d.box(274, 40, 210, '1  Straight lines', ['annealing: each net a', 'tree of straight lines,', '500 moves a part'], ORANGE)
    c = d.box(524, 40, 210, '2  Laid lines', ['the same moves, each net', 'laid on a coarse raster,', '300 moves a part'], ORANGE)
    e = d.box(774, 40, 202, '3  Settle', ['overlaps out; who is too', 'far from its pin pushes', 'others aside'], ORANGE)
    f = d.box(774, 204, 202, 'Best three', ['of some 8 tries'], GREY)
    g = d.box(524, 204, 210, 'The real router', ['lays each of the three'], GREY)
    h = d.box(274, 204, 210, "KiCad's rule check", ['new errors only'], BLUE)
    i = d.box(24, 204, 210, 'Plan', ['the one that routes best'], PURPLE)
    d.arrow(a.right, b.left), d.arrow(b.right, c.left), d.arrow(c.right, e.left), d.arrow(e.bottom, f.top), d.arrow(f.left, g.right), d.arrow(g.left, h.right), d.arrow(h.left, i.right)
    save(d, 'placer', 'The stages of the placer')


def edit():
    d = Drawing(1000, 560)
    lanes = {'You': (150, GREEN), 'KiCad': (500, BLUE), 'Agent (kc)': (850, ORANGE)}
    for name, (x, color) in lanes.items():
        d.box(x - 85, 20, 170, name, color=color)
        d.line((x, 60), (x, 540), color=color)
    you, kicad, agent = 150, 500, 850
    d.arrow((agent, 100), (kicad, 100), 'read C5 and the parts round it', color=ORANGE)
    d.arrow((kicad, 130), (agent, 130), 'as they are now', color=BLUE)
    d.arrow((you, 180), (kicad, 180), 'you move C5', color=GREEN)
    d.arrow((agent, 230), (kicad, 230), 'one edit, and what C5 was when read', color=ORANGE)
    d.arrow((kicad, 270), (agent, 270), 'refused: C5 is not where it was', color=RED)
    d.text(kicad - 14, 262, ['nothing has happened', 'to your board'], 13.5, SOFT, 'end')
    d.arrow((agent, 330), (kicad, 330), 'reads again, thinks again, sends', color=ORANGE)
    d.arrow((kicad, 370), (agent, 370), 'done, and what came of it', color=BLUE)
    d.arrow((kicad, 370), (you, 370), 'you see it; Edit > Undo "Move C5"', color=BLUE)
    d.arrow((you, 430), (kicad, 430), 'you route a track', color=GREEN)
    d.arrow((agent, 480), (kicad, 480), 'the next command, whatever it is', color=ORANGE)
    d.arrow((kicad, 516), (agent, 516), 'meanwhile, the person did "Route"', color=BLUE)
    save(d, 'edit', 'How an edit of the agent and yours keep out of each other’s way')


def freecad():
    d = Drawing(1000, 400)
    d.frame(24, 24, 440, 190, 'FreeCAD, as you have it open', BLUE)
    model = d.box(48, 62, 190, 'The open model', ['one undo step per edit', 'recomputed at once'], BLUE)
    addon = d.box(262, 62, 180, 'AgentBridge', ['an add-on,', 'comes with the skill'], BLUE)
    d.arrow(addon.left, model.right, both=True)
    fc = d.box(700, 62, 260, 'fc', ['a command: looks, edits, checks'], ORANGE)
    d.arrow((700, 95), (442, 95), 'Python, on a local socket', both=True, color=ORANGE)
    d.text(48, 180, "The agent's code runs inside FreeCAD, with a time limit.", 13.5, SOFT)
    d.frame(24, 250, 440, 126, 'KiCad', BLUE)
    board = d.box(48, 286, 190, 'The open board', ['outline, holes, parts'], BLUE)
    out = d.box(700, 286, 260, 'fc board', ['3D model + facts.json'], ORANGE)
    d.arrow(board.right, out.left, color=ORANGE)
    d.text(582, board.right[1] - 8, 'through kc', 13.5, ORANGE, 'middle')
    d.arrow(out.top, fc.bottom, color=ORANGE)
    d.text(818, 200, ['the case takes its', 'numbers from there'], 13.5, SOFT, 'end')
    save(d, 'freecad', 'How the agent reaches FreeCAD, and how a case gets the board')


for draw_it in harness, edit, router, placer, freecad:
    draw_it()
