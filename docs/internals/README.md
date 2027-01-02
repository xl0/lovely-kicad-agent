# Inside: how an agent works with KiCad here

For people who build agent harnesses. Not how to use it (the [project's README](../../README.md) and the skills say that), but what the agent sees, what it is trying to
do at each step, what comes back, and how the machinery underneath works.

1. This page: the contract between agent and tools.
2. **[Routing](routing.md)**: the router, what `kc route` puts round it, and a board of 285 lines taken from 24 open to 0 in several searches.
3. **[Placement](placement.md)**: roles from the netlist, annealing, the router as judge, and 94 parts placed from nothing.
4. [The bridges](bridges.md): edits in an open KiCad beside a person, and FreeCAD.

The runs in 2 and 3 were made for these pages on 28 December 2026, on two boards of [whisper-cam](https://github.com/xl0/whisper-cam) (CERN-OHL-S 2.0), on 16 cores of a
server. Commands and answers are as they were, shortened where it says `...`. "The agent" in them is the author of these pages (Claude), so the reasons given are the real ones.

## What runs where

![The agent has a shell tool and a file reader; kc talks to the open KiCad and to copies, and leaves plans on disk](images/harness.svg)

There are no tool schemas and no MCP server. A skill is a text and a command: `kc` for KiCad, `kp` for physics, `kr` for review, `kb` for parts, `fc` for FreeCAD. The agent needs a shell and a way to look at a PNG.

| Decision | Why | What it costs |
|---|---|---|
| **A command, not tools** | Works in any harness. Calls compose: edit, check and look in one shell call | Quoting; the harness's shell time limit; agents pipe answers through `tail` and lose lines |
| **Python for edits** (`kc py <<'EOF'`) | An edit is a loop over parts with sums in it. Models write that better than they fill in 40 parameters | Mistakes show only when it runs. So a block that fails changes nothing |
| **Declarative commands for searches** (`kc route`, `kc place`) | The model is bad at geometry over thousands of objects, a search is good at it. The model says what counts, the search finds the way | The search has to explain why it failed, in words the model can act on |
| **A process per call, state on disk** | Nothing to keep alive, a context compaction loses nothing. `kc route --apply 5` works an hour later, or from another agent | Start-up of each call; a plan can be out of date, so it is checked again when applied |
| **Little text up front** | `SKILL.md` is 12 KB. Another 69 KB in six references are read when the task needs them | An agent that skips a reference makes the mistakes that it warns of |

## Answers are written for the next decision

The answer of a tool is the only thing the model learns, so most of the work went into it. The same rules hold everywhere:

- **The verdict comes first**, in one line with the numbers to compare: `plan 2: 124 nets, 209 lines: 208 laid, 1 open. 3741 mm (straight 3191), 138 vias, 59 s`.
- **Capitals mean that something has to be decided:** `LINES STAY OPEN`, `NOTHING GAINED`, `CUTS FILLED COPPER OF SUPPLIES`, `AS IT LIES IS BETTER`.
- **A failure has a place, a kind and names.** Not "routing failed", but where the line is stuck, whether any way exists at all, and which nets took the room.
- **The next command is in the text**, with its argument: `--cost In2.Cu=3 opens one to tracks, which cut it`.
- **What was not checked is said**, and what the tool assumed.
- **Only what is new.** "0 errors that were not there before", not the 76 which the person knows about.

## Who may believe whom

1. **The search never judges itself.** The router's result is put on a copy in a KiCad without a window, and KiCad's own rule check decides. The placer's cost only picks
   candidates; the router lays them, and that decides.
2. **A plan is not an edit.** Searches never touch the open board. `--apply` sends the plan as one edit, one undo step, and refuses if the board has changed in a way that matters or if the plan
   would leave something open that is joined now.
3. **The agent looks for itself.** Each plan has a picture. Numbers don't show that a line makes a detour through a quiet corner.
4. **The agent can overrule the verdict**, with a reason. In [Placement](placement.md#step-3-the-verdict-says-no-the-agent-applies-it-anyway) it has to.

## What agents really do with it

Counted in the commands of 71 sub-agent sessions while the whisper-cam boards were made (commands as written; calls inside scripts are not in it):

| `kc py` | `kc drc` | `kc look` | `kc route` | `kc erc` | `kc undo` | `kp drop` | `kp impedance` | `kc place` |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 691 | 240 | 204 | 114 | 75 | 65 | 55 | 18 | 2 |

The work is a loop of edit, rule check, look. Searches are few but long. `kc place` hardly appears because the main agent used it, not its helpers.
65 undos are the tool working as intended: trying something on the board is cheap.

## The checks beside it

They follow the same contract, read only, and serve as the referee between rounds:

- `kp impedance` cuts across the tracks and solves the field there in 2D; `kp drop` solves the current in the copper of a net on two or three grids, and says how far these differ.
  An agent uses `kp drop` after a routing round: tracks that cut a filled area are no error for the rule check, but the voltage drop shows them.
- `kr` puts together what a review needs (pins, values, data sheets, what connects to what); the judgement is the model's. The skill has the list of what goes wrong, and asks for a source for each finding.
- `kb` holds a local copy of a parts catalogue against the order numbers in the schematic.

## Where it is weak

- **The order of work is the agent's problem.** The router negotiates only among the nets of one call. [Routing](routing.md#the-experiment-same-nets-four-orders) shows how much that matters: 1 to 67 open lines for the same nets.
- **Copper that carries current is not protected.** The router may cut a filled supply area with a slow line. It tells of planes it cuts, but no check says "too narrow now" unless the agent runs `kp drop`.
- **Safe defaults can work against a big change.** A rule that keeps the person's lines whole turned a search result with 6 open lines into one with 67.
- **Nothing here knows what a good board looks like.** In blind comparisons a person's placement was chosen each time over one made from nothing.
