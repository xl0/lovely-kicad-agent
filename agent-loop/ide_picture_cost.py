"""What a picture for an agent costs the person, who waits meanwhile: the canvas is copied, an area drawn, on the thread of the windows.

    ide_picture_cost.py BUILD PROJECT.kicad_pro [--source TREE] [--canvas opengl|software|vulkan] [--sides 1400,1000,700] [--out DIR]

Opens a copy of the project under Xvfb (`ide_client_test.Test`), selects this and that on the board and on the sheet with most
parts. Prints what KiCad does by itself, what copying the canvas takes (`CaptureView`), and what drawing the area (`RenderArea`, as for `kc look`), a line for each
of the sides: mm, pixels, ms for the picture and for the PNG (the quickest of three, from KiCad's trace KICAD_IDE), bytes. On the build host: RUN='...' agent-loop/all.sh, see README.md.
"""
import argparse, os, re, shutil, time
import ide_client_test
from ide_client_test import Test


class Cost(Test):
    def trace(self, start):
        with open(self.kicad.log.name, errors='replace') as f:
            f.seek(start)
            return f.read()

    def cost(self, what, doc, items, sides):
        self.select(doc)
        self.client.pushed(.5)
        start = os.path.getsize(self.kicad.log.name)
        self.select(doc, *items)
        told = self.client.pushed(2)
        line = next((l for l in (told[-1]['text'] if told else '').split('\n') if 'icture' in l), 'no word of a picture')
        log = re.findall(r'(described .*|copied .*)', self.trace(start))
        print(f'{what}: by itself: {line[:70]} [{", ".join(log)}]')
        ms = lambda log, what: float(re.search(what + r' .* in ([\d.]+) ms', log)[1])
        took = []
        for _ in range(3):
            start = os.path.getsize(self.kicad.log.name)
            view = self.kicad.call('CaptureView', 'SnapshotResponse', header=self.header(doc))
            took.append((ms(self.trace(start), 'copied'), ms(self.trace(start), 'encoded')))
        print(f'{what:42} the canvas as it is, {view.width:4} x {view.height:4}  copied {min(took)[0]:6.1f} ms  PNG {min(took)[1]:5.1f} ms  {os.path.getsize(view.path) / 1000:5.0f} kB')
        self.keep_pictures(re.sub(r'\W+', '-', what), view.path)
        for side in sides:
            took = []
            for _ in range(3):
                start = os.path.getsize(self.kicad.log.name)
                probe = self.kicad.call('RenderArea', 'SnapshotResponse', header=self.header(doc), items=items, width=side)
                kw = {'width': side} if probe.width >= probe.height else {'height': side}
                if kw != {'width': side}:
                    start = os.path.getsize(self.kicad.log.name)
                    probe = self.kicad.call('RenderArea', 'SnapshotResponse', header=self.header(doc), items=items, **kw)
                log = self.trace(start)
                took.append((ms(log, 'rendered'), ms(log, 'encoded')))
                if sum(took[-1]) > 3000:
                    break
            size = os.path.getsize(probe.path)
            draw, png = min(took)
            print(f'{what:42} {len(items):6} items  {probe.area.size.x_nm / 1e6:6.1f} x {probe.area.size.y_nm / 1e6:6.1f} mm  {probe.width:4} x {probe.height:4}  '
                  f'drawn {draw:7.1f} ms  PNG {png:5.1f} ms  {size / 1000:5.0f} kB', flush=True)
        self.keep_pictures(re.sub(r'\W+', '-', what), probe.path)

    def run(self, sides, out):
        try:
            self.start('kicad', self.pro, env={'WXTRACE': 'KICAD_IDE', 'KICAD_ENABLE_WXTRACE': '1'})
            self.open_editors()
            self.client, doc = self.raw(), self.board
            self.display.activate(self.pcb_window)   # else what is selected there is an echo
            parts = sorted(self.items(doc, 'KOT_PCB_FOOTPRINT', 'FootprintInstance'), key=lambda f: len(f.definition.items))
            tracks, vias = self.items(doc, 'KOT_PCB_TRACE', 'Track'), self.items(doc, 'KOT_PCB_VIA', 'Via')
            print(f'{self.name}: {len(parts)} parts, {len(tracks)} tracks, {len(vias)} vias')
            nets = [v.net.name for v in vias]
            busiest = max(set(nets), key=nets.count)
            of_net = [v for v in vias if v.net.name == busiest]
            middle = of_net[len(of_net) // 2]
            near = sorted(of_net, key=lambda v: abs(v.position.x_nm - middle.position.x_nm) + abs(v.position.y_nm - middle.position.y_nm))
            self.cost('a via', doc, [middle.id], sides)
            self.cost('the 3 vias of a net nearest to it', doc, [v.id for v in near[:3]], sides)
            self.cost('a small part', doc, [parts[len(parts) // 4].id], sides)
            self.cost('the part with most pads', doc, [parts[-1].id], sides)
            self.cost('all vias of the busiest net', doc, [v.id for v in of_net], sides)
            self.cost('all parts', doc, [p.id for p in parts], sides)
            # Selecting a part on the board has taken the schematic to its sheet
            self.select(doc, parts[-1].id)
            time.sleep(3)
            self.display.activate(self.sch_window)
            self.follow_sheet()
            sch = self.schematic
            symbols = sorted((s for s in self.items(sch, 'KOT_SCH_SYMBOL', 'SchematicSymbolInstance')), key=lambda s: len(s.definition.items))
            print(f'sheet with {len(symbols)} symbols')
            self.cost('sheet: a small symbol', sch, [symbols[0].id], sides)
            self.cost('sheet: the largest symbol', sch, [symbols[-1].id], sides)
            self.cost('sheet: all symbols', sch, [s.id for s in symbols], sides)
        finally:
            if self.kicad:
                self.kicad.terminate()
            self.display.close()
            if out:
                shutil.copytree(f'{self.dir}/pictures', out, dirs_exist_ok=True)


if __name__ == '__main__':
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('build')
    a.add_argument('project')
    a.add_argument('--source', default=f'{os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}/kicad-lovely')
    a.add_argument('--canvas', choices=['software', 'opengl', 'vulkan'], default='opengl')
    a.add_argument('--sides', default='1400,1000,700')
    a.add_argument('--out', help='a directory for the pictures, of the last of the sides')
    a = a.parse_args()
    Cost(os.path.abspath(a.build), a.project, a.source, True, a.canvas).run([int(s) for s in a.sides.split(',')], a.out)
