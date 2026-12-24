#!/usr/bin/python3
"""Do a person watching a bed and an agent working in it stay out of each other's way? The person is a viewer of the one bed
running inside another, so nothing opens on the real display.

    test_bed.py PROJECT.kicad_pro [OUT_DIR]     prints what fails; OUT_DIR gets screenshots
"""
import os
import signal
import subprocess
import sys
import time

from bed import Bed, X, vnc, xtest

project, out = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None
if out:
    os.makedirs(out, exist_ok=True)
failed = []


def check(what, ok):
    print('ok  ' if ok else 'FAIL', what)
    if not ok:
        failed.append(what)


def pointer(bed):
    p = bed.x.screen().root.query_pointer()
    return p.root_x, p.root_y


def move(bed, x, y):
    xtest.fake_input(bed.x, X.MotionNotify, x=x, y=y)
    bed.x.sync()
    time.sleep(0.4)


vnc('Xtigervnc')
agent, person = Bed.up(project, 'test-agent', bare=True), Bed.up(project, 'test-person', bare=True)
try:
    person.start('vncviewer', '-FullScreen', f'{agent.dir}/rfb.sock')
    person.wait(lambda: any('bed test-agent' in w[0] for w in person.windows()), 'the viewer')
    person.focus('bed test-agent')  # over the KiCad in that bed
    time.sleep(1)
    move(person, 700, 500)
    start = pointer(agent)
    move(person, 800, 560)
    check('the person can point in the bed', pointer(agent) == (start[0] + 100, start[1] + 60))
    with agent.control('testing'):
        before = pointer(agent)
        move(person, 300, 300)
        check("the person's pointer is ignored while the agent has control", pointer(agent) == before)
        agent.click(900, 700)
        check("the agent's arrives", pointer(agent) == (900, 700))
        time.sleep(0.1)
        if out:
            agent.shot(f'{out}/control.png', pointer=True)
            agent.shot(f'{out}/plain.png')
            person.shot(f'{out}/viewer.png')
        focused = agent.x.get_input_focus().focus
        focused = focused if isinstance(focused, int) else focused.id
    time.sleep(0.2)
    now = agent.x.get_input_focus().focus
    check('what is drawn takes no focus', (now if isinstance(now, int) else now.id) == focused)
    move(person, 720, 520)
    a = pointer(agent)
    move(person, 740, 540)
    check('the person has it back after', pointer(agent) == (a[0] + 20, a[1] + 20))
    dying = subprocess.Popen([sys.executable, '-c', 'import bed, time\nwith bed.Bed("test-agent").control(): print(1, flush=True); time.sleep(60)'],
                             cwd=os.path.dirname(os.path.abspath(__file__)), stdout=subprocess.PIPE)
    dying.stdout.readline()
    b = pointer(agent)
    move(person, 600, 400)
    check('ignored while another process holds it', pointer(agent) == b)
    dying.send_signal(signal.SIGKILL)
    dying.wait()
    time.sleep(0.2)
    move(person, 650, 450)
    c = pointer(agent)
    move(person, 660, 460)
    check('back when that process is killed', pointer(agent) == (c[0] + 10, c[1] + 10) and c != b)
finally:
    agent.down()
    person.down()
sys.exit(bool(failed))
