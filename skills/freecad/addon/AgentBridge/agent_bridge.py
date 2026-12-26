"""The agent's way into the FreeCAD a person has open. Started by InitGui.py when FreeCAD's window comes up.

One request per connection on a Unix socket, `$FC_AGENT_SOCK` or `${TMPDIR:-/tmp}/freecad-agent/<pid>.sock`: a JSON object,
then EOF; the answer is a JSON object. Every answer has "seq", the number of the last event, to pass as "since" next time.

  {"op": "status"}                     answered on the socket thread, also while the GUI thread is stuck
  {"op": "busy"}                       why an edit would wait now, or null
  {"op": "read", "code"}               Python in the GUI thread; what it puts in `out` comes back. Waits ("busy") while a
                                       document recomputes: 26.3 recomputes on a worker thread, which stops at each signal
                                       for the GUI thread; Python run there would see a half-made model and stall the work
  {"op": "edit", "message", "code",    one undo step named `message`, all or nothing: an exception, a dialog the code
   "since", "relies_on",               opened, or a feature the recompute leaves in error drops all of it. Refused ("busy")
   "allow_errors", "new_doc"}          while the person is at work; refused ("changed") if they changed a relied-on object
                                       since event `since`
  {"op": "undo", "message", "since"}   the agent's own last step, only while it is the last and nobody did anything since
  {"op": "events", "since"}            what happened after event `since`, and who did it (agent, person, disk)
Code runs with: App, Gui, Part, Sketcher, doc (the named or active document), out (dict), lib, pic, case, checks.

Time limits: "limit" seconds per request (default: read 30, edit 120). Past it, the socket thread raises Stop into the
GUI thread's Python (PyThreadState_SetAsyncExc): an edit is rolled back, the answer is "stopped". Python is only
interrupted between its own steps: a long FreeCAD operation in C++ (a boolean, a recompute) runs to its end first, and
the answer is "stopping" if that takes over 10 s more. A client that goes away (the socket thread sends a space every
second, which JSON ignores, and notices the broken pipe) has its request stopped, or dropped if it has not started.
"""
import contextlib, ctypes, io, itertools, json, os, socket, sys, threading, time, traceback
import FreeCAD as App
import FreeCADGui as Gui
from PySide6 import QtCore, QtWidgets

HERE = os.path.dirname(os.path.abspath(__file__))
SOCK = os.environ.get("FC_AGENT_SOCK") or os.path.join(os.environ.get("TMPDIR", "/tmp"), "freecad-agent", "%d.sock" % os.getpid())
NOISE = {"Shape", "_ElementMapVersion", "ExpressionEngine", "Visibility", "_Body", "Label2", "TipPrevious"}
TESTS = os.environ.get("FC_AGENT_TESTS") == "1"
LIMITS = {"read": 30, "edit": 120, "undo": 120}


class Stop(BaseException):
    """Raised into the agent's code when its time is up or its client went away (BaseException: `except Exception` in
    that code does not swallow it)."""


CURRENT = {}       # the request being handled: its box (see client())


def stop_requested():
    if CURRENT.get("stop"):
        raise Stop(CURRENT["stop"])


class Events:
    """Changes to documents, numbered, each with who made it: 'agent' inside a request, 'disk' for files, else 'person'.
    log: (seq, who, doc, kind, object, detail). During an edit, `recomputed` collects the objects the recompute redid."""

    def __init__(self):
        self.log, self.seq, self.last, self.actor = [], itertools.count(1), 0, "person"
        self.recomputed = None
        self.files = {}                # document -> (path, mtime, size) as last read or written by FreeCAD
        self.told = set()              # documents whose changed file was already told

    def add(self, doc, kind, obj="", detail="", who=None):
        self.last = next(self.seq)
        self.log.append((self.last, who or self.actor, doc, kind, obj, detail))
        del self.log[:-5000]

    def since(self, n, who=None):
        return [e for e in self.log if e[0] > n and (who is None or e[1] == who)]

    @staticmethod
    def derived(o, prop):
        """What a recompute derives is nobody's change."""
        d = getattr(o, "Document", None)
        return prop in NOISE or d is None or d.Recomputing or "Output" in o.getPropertyStatus(prop)

    # document observer slots
    def slotCreatedObject(self, o): self.add(o.Document.Name, "created", o.Name, o.TypeId)
    def slotDeletedObject(self, o): self.add(o.Document.Name, "deleted", o.Name, o.Label)
    def slotChangedObject(self, o, prop):
        if not self.derived(o, prop):
            self.add(o.Document.Name, "changed", o.Name, prop)
    def slotRecomputedObject(self, o):
        if self.recomputed is not None:
            self.recomputed.add(o.Name)
    def slotUndoDocument(self, d): self.add(d.Name, "undo", "", ",".join(d.RedoNames[:1]))
    def slotRedoDocument(self, d): self.add(d.Name, "redo", "", ",".join(d.UndoNames[:1]))
    def slotCreatedDocument(self, d): self.add(d.Name, "opened")
    def slotDeletedDocument(self, d):
        self.add(d.Name, "closed")
        self.files.pop(d.Name, None)
    def slotFinishRestoreDocument(self, d): self.note_file(d)
    def slotFinishSaveDocument(self, d, path):
        self.note_file(d, path)
        self.add(d.Name, "saved", "", path)

    def slotStartSaveDocument(self, d, path):
        if self.changed_on_disk(d):
            bak = "it is kept as a .FCBak backup" if App.ParamGet("User parameter:BaseApp/Preferences/Document").GetBool(
                "CreateBackupFiles", True) else "backups are off: it is lost"
            tell("%s was changed on disk by another program since FreeCAD read it. This save replaces that version; %s."
                 % (os.path.basename(path), bak))

    def note_file(self, d, path=None):
        path = path or d.FileName
        if path and os.path.exists(path):
            st = os.stat(path)
            self.files[d.Name] = (path, st.st_mtime_ns, st.st_size)
            self.told.discard(d.Name)

    def changed_on_disk(self, d):
        f = self.files.get(d.Name)
        if not f or not os.path.exists(f[0]):
            return False
        st = os.stat(f[0])
        return (st.st_mtime_ns, st.st_size) != f[1:]

    def poll_files(self):
        """Every 2 s: a file changed by another program is told once, to the person and to the agent."""
        for name, d in App.listDocuments().items():
            if name not in self.files:
                self.note_file(d)      # opened since: FreeCAD has just read it
            if name not in self.told and self.changed_on_disk(d):
                self.told.add(name)
                self.add(name, "file_changed", "", self.files[name][0], who="disk")
                tell("%s was changed on disk by another program. FreeCAD keeps what it has open; saving would replace "
                     "that version." % os.path.basename(self.files[name][0]))


EV = Events()


def tell(text):
    """Tell the person without stopping them: the status bar (for 30 s) and the report view; no window (a message box
    would sit in front of their work)."""
    App.Console.PrintWarning(text + "\n")
    Gui.getMainWindow().statusBar().showMessage(text, 30000)


def busy(for_read=False):
    """Why a request must wait now, or None. Reads only wait for a recompute."""
    for d in App.listDocuments().values():
        if d.Recomputing:
            return "%s is recomputing" % d.Name
    if for_read:
        return None
    app = QtWidgets.QApplication
    if app.mouseButtons() != QtCore.Qt.NoButton:
        return "the person holds a mouse button (dragging)"
    if app.activePopupWidget():
        return "a menu is open"
    w = app.activeModalWidget()
    if w:
        return "a dialog is open: %s" % (w.windowTitle() or type(w).__name__)
    gd = Gui.ActiveDocument
    if gd and gd.getInEdit():
        return "the person is editing %s" % gd.getInEdit().Object.Label
    if Gui.Control.activeDialog():
        return "a task panel is open"
    if App.getActiveTransaction():
        return "the person's step %r is open" % App.getActiveTransaction()[0]
    for d in App.listDocuments().values():
        if d.HasPendingTransaction:
            return "%s has an open transaction" % d.Name
    return None


def errors(doc, shapes_of=()):
    """Objects in error, {name: why}: by their state, and for the objects in `shapes_of` also by their shape's validity."""
    bad = {}
    for o in doc.Objects:
        st = o.State
        if "Invalid" in st or "Error" in st:
            bad[o.Name] = ",".join(st) + ": " + o.getStatusString()
        elif o.Name in shapes_of and o.isDerivedFrom("Part::Feature") and not o.Shape.isNull() and not o.Shape.isValid():
            bad[o.Name] = "shape not valid"
    return bad


def namespace(doc):
    import Part, Sketcher, importlib
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import agent_parts, agent_lib, agent_pic, agent_case, agent_checks
    for m in (agent_parts, agent_lib, agent_pic, agent_case, agent_checks):
        importlib.reload(m)            # a changed skill takes effect without restarting FreeCAD
    return {"App": App, "Gui": Gui, "FreeCAD": App, "FreeCADGui": Gui, "Part": Part, "Sketcher": Sketcher, "doc": doc,
            "out": {}, "lib": agent_lib, "pic": agent_pic, "case": agent_case, "checks": agent_checks}


class DialogWatch:
    """While the agent's code runs: a modal dialog or menu it opens is closed at once and makes the request fail
    (a dialog would otherwise wait for the person with the GUI thread in the agent's hands)."""

    def __init__(self):
        self.before = QtWidgets.QApplication.activeModalWidget()
        self.closed = []
        self.timer = QtCore.QTimer()
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.check)

    def check(self):
        app = QtWidgets.QApplication
        for w in (app.activeModalWidget(), app.activePopupWidget()):
            if w is not None and w is not self.before:
                self.closed.append(w.windowTitle() or type(w).__name__)
                if isinstance(w, QtWidgets.QDialog):
                    w.reject()
                else:
                    w.close()

    def __enter__(self):
        self.timer.start()
        return self

    def __exit__(self, *a):
        self.timer.stop()


def run_code(code, ns):
    buf = io.StringIO()
    with DialogWatch() as watch, contextlib.redirect_stdout(buf):
        exec(compile(code, "<agent>", "exec"), ns)
    stop_requested()                   # a Stop that a FreeCAD callback swallowed
    if watch.closed:
        raise RuntimeError("the code opened a dialog, closed again unanswered: %s" % ", ".join(watch.closed))
    return buf.getvalue()


def sizes(doc):
    """{body: (volume, solids)} of the document's bodies and loose shapes."""
    r = {}
    for o in doc.Objects:
        if o.TypeId == "PartDesign::Body" or (o.isDerivedFrom("Part::Feature") and not o.InList and o.TypeId != "PartDesign::Body"
                                             and not o.isDerivedFrom("PartDesign::Feature")):
            sh = o.Shape
            r[o.Name] = (0.0, 0) if sh.isNull() else (round(sh.Volume, 1), len(sh.Solids))
    return r


def changes(a, b):
    """How the bodies' volumes and solids changed: ({body: "12000 -> 8000 mm3 (-33 %), 1 solid"}, [warnings])."""
    out, warn = {}, []
    for n in sorted(set(a) | set(b)):
        v0, s0 = a.get(n, (0.0, 0))
        v1, s1 = b.get(n, (0.0, 0))
        if (v0, s0) == (v1, s1):
            continue
        pct = (v1 - v0) / v0 * 100 if v0 else 0
        out[n] = "%g -> %g mm3%s, %d -> %d solids" % (v0, v1, " (%+.0f %%)" % pct if v0 else "", s0, s1)
        if v0 and v1 < v0 * 2 / 3:
            warn.append("%s lost %.0f %% of its volume (%g -> %g mm3): look whether that was meant" % (n, -pct, v0, v1))
        if s1 != s0 and s1 != 1:
            warn.append("%s now has %d solids (was %d): parts of it no longer hang together" % (n, s1, s0))
    return out, warn


def touched(doc, mine):
    """What the edit made, removed and changed, without the bookkeeping objects (origins, planes, axes)."""
    skip = ("App::Origin", "App::Plane", "App::Line", "App::Point")
    made = [o for _, _, d, k, o, x in mine if k == "created" and not x.startswith(skip)]
    made = list(dict.fromkeys(made))
    gone = list(dict.fromkeys(o for _, _, d, k, o, x in mine if k == "deleted"))
    changed = []
    for _, _, d, k, o, x in mine:
        if k == "changed" and o and o not in made and o not in gone and o not in changed:
            ob = doc.getObject(o)
            if ob is not None and ob.TypeId not in skip:
                changed.append(o)
    r = {}
    for key, v in (("made", made), ("removed", gone), ("changed", changed)):
        if v:
            r[key] = v if len(v) <= 12 else v[:12] + ["... %d more" % (len(v) - 12)]
    return r


def ev_json(evs):
    return [dict(seq=s, who=w, doc=d, kind=k, obj=o, detail=x) for s, w, d, k, o, x in evs]


def ms(t):
    return round((time.perf_counter() - t) * 1000, 1)


def handle(req):
    op = req["op"]
    doc = App.getDocument(req["doc"]) if req.get("doc") else App.ActiveDocument
    if op == "events":
        return {"events": ev_json(EV.since(req.get("since", 0)))}
    if op == "busy":
        return {"busy": busy()}
    if op == "as_person" and TESTS:        # tests only: code run later from the event loop, as the person's
        def later():
            try:
                exec(compile(req["code"], "<person>", "exec"), namespace(doc))
            except Exception:
                traceback.print_exc()
        QtCore.QTimer.singleShot(req.get("delay_ms", 0), later)
        return {"status": "ok"}
    if op == "read":
        why = busy(for_read=True)
        if why:
            return {"status": "busy", "why": why}
        ns, t, before = namespace(doc), time.perf_counter(), EV.last
        EV.actor = "agent"
        try:
            text = run_code(req["code"], ns)
        except Stop as e:
            return {"status": "stopped", "why": CURRENT.get("stop") or str(e), "ms": ms(t),
                    "warning": "the read changed the document" if EV.since(before, "agent") else None}
        finally:
            EV.actor = "person"
        r = {"status": "ok", "out": ns["out"], "stdout": text, "ms": ms(t)}
        if EV.since(before, "agent"):
            r["warning"] = "the read changed the document"
        return r
    if op == "save":            # saving is the person's: only in a FreeCAD fc start started, or when they asked
        if os.environ.get("FC_AGENT_STARTED") != "1" and not req.get("asked"):
            return {"status": "refused", "why": "this is the person's FreeCAD: saving %s is theirs. Save only if they told you "
                    "to (fc save --asked%s)" % (doc.Name if doc else "it", " PATH, a new name too" if req.get("path") else "")}
        why = busy()
        if why:
            return {"status": "busy", "why": why}
        if doc is None:
            return {"status": "failed", "error": "no document"}
        if req.get("path"):
            doc.saveAs(req["path"])
        elif doc.FileName:
            doc.save()
        else:
            return {"status": "failed", "error": "%s was never saved: give a path" % doc.Name}
        Gui.getDocument(doc.Name).Modified = False      # App's save leaves the window's "modified" mark
        return {"status": "ok", "saved": doc.FileName}
    if op == "unsaved":         # as FreeCAD's own "save changes?" sees it
        return {"unsaved": [n for n in App.listDocuments() if Gui.getDocument(n) is not None and Gui.getDocument(n).Modified]}
    if op == "undo":
        why = busy()
        if why:
            return {"status": "busy", "why": why}
        if not doc.UndoNames or doc.UndoNames[0] != req["message"]:
            if req["message"] in doc.RedoNames:
                return {"status": "refused", "why": "the person has already undone %r: it is in their redo list" % req["message"]}
            return {"status": "refused", "why": "%r is not the last step any more: the last is %r; undo would take back the "
                    "person's step: ask them" % (req["message"], (doc.UndoNames or ["nothing"])[0])}
        later = [e for e in EV.since(req.get("since", 0), "person") if e[2] == doc.Name]
        if later:
            return {"status": "refused", "why": "the person changed things since", "events": ev_json(later)[-20:]}
        EV.actor = "agent"
        try:
            doc.undo()
            doc.recompute()
        finally:
            EV.actor = "person"
        return {"status": "ok", "undo": doc.UndoNames[:3], "redo": doc.RedoNames[:3]}
    if op == "edit":
        why = busy()
        if why:
            return {"status": "busy", "why": why}
        made = None
        if req.get("new_doc"):
            EV.actor = "agent"
            try:
                doc = made = App.newDocument(req["new_doc"])  # becomes the active document
            finally:
                EV.actor = "person"
        if doc is None:
            return {"status": "failed", "error": "no document open; pass new_doc"}
        since = req.get("since")
        if since is not None:
            mine = set(req.get("relies_on", []))
            theirs = [e for e in EV.since(since, "person") if e[2] == doc.Name and (e[4] in mine or e[3] in ("undo", "redo"))]
            if theirs:
                return {"status": "changed", "events": ev_json(theirs)}
        errs0 = errors(doc)
        size0 = sizes(doc)
        t, ns, start = time.perf_counter(), namespace(doc), EV.last
        EV.actor, EV.recomputed = "agent", set()
        doc.openTransaction(req["message"])
        try:
            text = run_code(req["code"], ns)
            doc.recompute()
            stop_requested()
            new = {k: v for k, v in errors(doc, EV.recomputed).items() if k not in errs0}
            if new and not req.get("allow_errors"):
                raise RuntimeError("recompute left errors: %s" % new)
        except (Exception, Stop) as e:
            doc.abortTransaction()
            doc.recompute()
            left = errors(doc)
            if made is not None:               # a document made for this edit goes with it
                EV.actor = "agent"
                App.closeDocument(made.Name)
                EV.actor = "person"
                left = {}
            if isinstance(e, Stop):
                return {"status": "stopped", "why": (CURRENT.get("stop") or str(e)) + "; nothing of it stays", "ms": ms(t)}
            return {"status": "failed", "error": "".join(traceback.format_exception_only(e)).strip(),
                    "trace": traceback.format_exc()[-2000:], "ms": ms(t), "errors_after_abort": left}
        finally:
            EV.actor, EV.recomputed = "person", None
        doc.commitTransaction()
        mine = EV.since(start, "agent")
        theirs = [e for e in EV.since(since) if e[1] != "agent"] if since is not None else []
        bodies, warn = changes(size0, sizes(doc))
        r = {"status": "ok", "out": ns["out"], "stdout": text, "ms": ms(t), "errors": errors(doc),
             "bodies": bodies, "touched": touched(doc, mine), "others_since": ev_json(theirs)[-50:]}
        if warn:
            r["warnings"] = warn
        return r
    raise ValueError("unknown op %r" % op)


class Pump(QtCore.QObject):
    """Lives in the GUI thread; the socket threads hand it jobs (boxes) through a queued signal.
    box: req, done (Event), lock, thread (the GUI thread's id while running), running, stop (why, once asked), answer."""
    job = QtCore.Signal(object)

    def __init__(self):
        super().__init__()
        self.running = False
        self.job.connect(self.run, QtCore.Qt.QueuedConnection)

    def run(self, box):
        if self.running:        # a recompute or picture let events through inside another job: later
            QtCore.QTimer.singleShot(20, lambda: self.run(box))
            return
        if box.get("stop"):     # its client went away before it started
            box["done"].set()
            return
        self.running = True
        with box["lock"]:
            box["thread"], box["running"] = threading.get_ident(), True
        CURRENT.clear()
        CURRENT.update(box)
        CURRENT["box"] = box
        try:
            try:
                box["answer"] = handle(box["req"])
            except Stop as e:
                box["answer"] = {"status": "stopped", "why": str(e)}
            except Exception as e:
                box["answer"] = {"status": "error", "error": repr(e), "trace": traceback.format_exc()[-3000:]}
            finally:
                with box["lock"]:
                    box["running"] = False
                    if box.get("sent"):          # a Stop on its way that came too late: not into someone else's code
                        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(box["thread"]), None)
        except Stop:
            pass
        finally:
            CURRENT.clear()
            self.running = False
            box.setdefault("answer", {"status": "stopped", "why": box.get("stop")})
            box["answer"]["seq"] = EV.last
            box["done"].set()


def stop(box, why):
    """From a socket thread: stop the box's request (raise Stop into the GUI thread's Python), or drop it if it waits."""
    with box["lock"]:
        box["stop"] = why
        if CURRENT.get("box") is box:
            CURRENT["stop"] = why
        if box.get("running") and not box.get("sent"):
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(box["thread"]), ctypes.py_object(Stop))
            box["sent"] = True


def client(c):
    """One connection; an unexpected fault in it is told to the client (and kept in the socket's .log), never silent."""
    with c:
        try:
            serve_one(c)
        except Exception:
            text = traceback.format_exc()
            with open(SOCK[:-5] + ".log" if SOCK.endswith(".sock") else SOCK + ".log", "a") as f:
                f.write(time.strftime("%F %T ") + text + "\n")
            with contextlib.suppress(OSError):
                c.sendall(json.dumps({"status": "error", "error": text[-1500:]}).encode(), socket.MSG_NOSIGNAL)


def serve_one(c):
    data = b""
    while chunk := c.recv(65536):
        data += chunk
    req = json.loads(data)
    if req["op"] == "status":
        ans = {"version": App.Version()[:3], "pid": os.getpid(), "seq": EV.last, "gui_busy": PUMP.running,
               "docs": {n: EV.files.get(n, ("",))[0] for n in list(App.listDocuments())},
            "active": App.ActiveDocument.Name if App.ActiveDocument else None}
        c.sendall(json.dumps(ans, default=str).encode(), socket.MSG_NOSIGNAL)
        return
    limit = float(req.get("limit") or LIMITS.get(req["op"], 30))
    box = {"req": req, "done": threading.Event(), "lock": threading.Lock()}
    PUMP.job.emit(box)
    t0, started, asked = time.time(), None, None
    ans = None
    while not box["done"].wait(1.0):
        try:
            c.sendall(b" ", socket.MSG_NOSIGNAL)                  # still there? (JSON ignores leading spaces)
        except OSError:                          # MSG_NOSIGNAL: FreeCAD would die of SIGPIPE otherwise
            stop(box, "the client went away")
            return
        now = time.time()
        if box.get("running") and started is None:
            started = now
        if started and asked is None and now - started > limit:
            stop(box, "time limit of %g s reached (pass a larger limit if the work needs it)" % limit)
            asked = now
        if asked and now - asked > 10:
            ans = {"status": "stopping", "why": "time limit reached, but FreeCAD is inside one long operation (C++), "
                   "which Python cannot interrupt; the request stops when it returns, an edit is then rolled back"}
            break
        if started is None and now - t0 > 300:
            stop(box, "FreeCAD's GUI thread did not take the request for 300 s")
            ans = {"status": "timeout", "why": "FreeCAD's GUI thread did not take the request for 300 s; dropped"}
            break
    if ans is None:
        ans = box["answer"]
    try:
        c.sendall(json.dumps(ans, default=str).encode(), socket.MSG_NOSIGNAL)
    except OSError:
        pass                                 # the client left at the last moment: nothing to tell


def serve():
    os.makedirs(os.path.dirname(SOCK), mode=0o700, exist_ok=True)
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    s = socket.socket(socket.AF_UNIX)
    s.bind(SOCK)
    os.chmod(SOCK, 0o600)
    s.listen(8)
    while True:
        c, _ = s.accept()
        threading.Thread(target=client, args=(c,), daemon=True).start()


PUMP = None
POLL = None


def start():
    global PUMP, POLL
    if PUMP is not None:
        return
    PUMP = Pump()
    App.addDocumentObserver(EV)
    for d in App.listDocuments().values():
        EV.note_file(d)
    POLL = QtCore.QTimer()
    POLL.setInterval(2000)
    POLL.timeout.connect(EV.poll_files)
    POLL.start()
    threading.Thread(target=serve, daemon=True, name="agent-bridge").start()
    App.Console.PrintLog("agent bridge on %s\n" % SOCK)
