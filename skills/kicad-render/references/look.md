# How it is done, and what was tried

`facts.py` (in `kc py`) asks the open board for what a GLB lacks; `glb.py` reads and joins; `looks.py` is colours to materials and `views.py` is where the camera goes, both plain numbers;
`scene.py` runs in Blender. One unit is 1 mm, board coordinates, y turned round.

**Solder mask.** KiCad gives it as a flat transparent sheet 15 um above the copper. Rendered like that it is noisy and flat. Instead the scene is first rendered from straight above with copper
white, laminate grey, holes black (`copper_map`), and with that picture an opaque mask is painted: lighter over copper, raised at its edges. A slow change in gloss keeps large areas from looking dead.
- A glossy mask under a large lamp washes out: low specular, roughness never under .3.
- The colour in the GLB is sRGB numbers in a field for linear ones, and a fifth darker if it is from the stackup. Read as linear it is far too pale.

**Metal or not.** Parts come without names of materials; glTF's default makes all of them rough metal. The colours of KiCad's library are a short list (`LIBRARY`, counted over its STEP files).
For the rest: greys of middle brightness are steel, yellowish ones gold, brownish greys pins if they cover little of the part. Never silently: `REPORT['guessed']`.

**Black** plastic in real black loses its shape: dark grey, a little grain, and a bevel node on the normals so that edges catch light. Not on the board's copper: pads lie in one plane with
the rings of their holes, and a bevel node makes blotches there.

**Colours on the screen.** AgX pales strong colours. "Khronos PBR Neutral" keeps them and holds back only what would be plain white: steel shells, tin.

**Bare modules.** A compute module or the like as a plain block, as large as a third of the board, draws the eye and looks like a placeholder. Left as it is, as only the person knows
whether it belongs in the picture: the agent asks, `--part REF=hide`.

**Light** goes with the camera, so that each shot has the same. For the board at an angle: large lamps near it, from behind left, from the front, and a strip from behind. From straight above
those make the gold bright at one end and brown at the other: there a sun and an even sky.

**Shadow** is a picture of its own (the board hidden from the camera, the floor a shadow catcher) and is laid under the board afterwards: so it can be lighter than it is,
and a white background is really white. Making it lighter in one picture with the board gave the board dark or ragged edges.

**Camera.** The place from which all corners of all parts just fit is worked out, not searched (`views.perspective`). From above without perspective, else tall parts lean outwards over the texts.
A close-up round named parts leaves a good part of the picture to their neighbours: at first it was tight, and cut the capacitors of the same stage in half.
In a close-up the opening of the lens is so that the parts named stay sharp, about a pixel; the rest falls where it falls (`views.aperture`).
