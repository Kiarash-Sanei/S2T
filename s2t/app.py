"""The desktop app: transcribe, correct the text and export it."""

from __future__ import annotations

import queue
import signal
import sqlite3
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GLibUnix", "2.0")
from gi.repository import Adw, Gdk, Gio, GLib, GLibUnix, Gtk, Pango  # noqa: E402

from .board import Document, Row, clock, is_rtl  # noqa: E402
from .capture import CaptureError, file_stream, list_devices, live_stream  # noqa: E402
from .engine import Engine, EngineError  # noqa: E402
from .history import LANGUAGE_NAMES, History, Recorder  # noqa: E402
from .live import LiveSession  # noqa: E402
from .meter import METER_FLOOR_DB  # noqa: E402

SOURCES = (("Microphone and system", ("mic", "system")), ("Microphone", ("mic",)),
           ("System audio", ("system",)), ("File…", ()))
SOURCE_NAMES = {"both": "Microphone and system", "mic": "Microphone",
                "system": "System audio"}  # as saved; a file is saved by its name
FILE = len(SOURCES) - 1  # its place in the list
LANGUAGES = (("Auto", None), ("English", "en"), ("فارسی", "fa"))

CSS = """
.cell { padding: 8px 10px; border-radius: 8px; font-weight: normal; }
.cell.chosen { background: alpha(@accent_bg_color, 0.18);
               box-shadow: inset 0 0 0 2px @accent_bg_color; }
.cell .draft { opacity: 0.55; }
.utterance { padding: 8px; }
.speaker-Me { color: @accent_color; font-weight: bold; }
.speaker-Them { color: color-mix(in srgb, #c061cb 60%, currentColor); font-weight: bold; }
.speaker-File { font-weight: bold; }
.editor { padding: 8px; border-radius: 8px; background: @view_bg_color;
          box-shadow: inset 0 0 0 1px alpha(currentColor, 0.25); }
.editor text { background: none; }
.dropping { box-shadow: inset 0 0 0 3px @accent_bg_color; }
"""


def dropdown(names, tooltip: str) -> Gtk.DropDown:
    widget = Gtk.DropDown.new_from_strings(list(names))
    widget.set_tooltip_text(tooltip)
    return widget


def set_text(label: Gtk.Label, text: str) -> None:
    label.set_text(text)
    label.set_xalign(1.0 if is_rtl(text) else 0.0)


class UtteranceView(Gtk.Box):
    """One utterance: every engine's version, of which one is chosen."""

    def __init__(self, document: Document, row: Row, changed):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("card")
        self.add_css_class("utterance")
        self._document = document
        self._row = row
        self._changed = changed

        top = Gtk.Box(spacing=8)
        self._time = Gtk.Label(css_classes=["dim-label", "numeric"])
        self._edited = Gtk.Label(label="edited", css_classes=["dim-label"], visible=False)
        self.edit_button = Gtk.Button(
            icon_name="document-edit-symbolic", css_classes=["flat"], hexpand=True,
            halign=Gtk.Align.END, tooltip_text="Edit the text")
        self.edit_button.connect("clicked", lambda _: self.open_editor())
        for widget in (self._time,
                       Gtk.Label(label=row.speaker, css_classes=[f"speaker-{row.speaker}"]),
                       self._edited, self.edit_button):
            top.append(widget)
        self.append(top)

        versions = Gtk.Box(spacing=8, homogeneous=True)
        self.cells: dict[str, Gtk.Button] = {}
        for name in document.labels:
            label = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                              valign=Gtk.Align.START, width_chars=12)
            cell = Gtk.Button(child=label, css_classes=["flat", "cell"],
                              tooltip_text="Double-click to edit" if len(document.labels) == 1
                              else f"Use {name}; double-click to edit")
            cell.connect("clicked", self._on_pick, name)
            clicks = Gtk.GestureClick(propagation_phase=Gtk.PropagationPhase.CAPTURE)
            clicks.connect("pressed", self._on_press, name)
            cell.add_controller(clicks)
            self.cells[name] = cell
            versions.append(cell)
        self.append(versions)

        self.editor = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False,
                                   css_classes=["editor"])
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.editor.add_controller(keys)
        done = Gtk.Button(label="Done", css_classes=["suggested-action"])
        done.connect("clicked", lambda _: self.close_editor(keep=True))
        restore = Gtk.Button(label="Restore original")
        restore.connect("clicked", self._on_restore)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        buttons.append(restore)
        buttons.append(done)
        self._editor_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                                   visible=False)
        self._editor_box.append(self.editor)
        self._editor_box.append(buttons)
        self.append(self._editor_box)
        self.refresh()

    def refresh(self) -> None:
        document, row = self._document, self._row
        chosen = document.chosen(row)
        self._time.set_text(f"{clock(row.start)}–{clock(row.end)}")
        self._edited.set_visible(chosen is not None and document.is_edited(row, chosen))
        self.edit_button.set_sensitive(chosen is not None)
        for name, cell in self.cells.items():
            text, style = row.cell(name)
            if name == chosen and document.is_edited(row, name):
                text = document.text(row) or "(left out)"
            label = cell.get_child()
            set_text(label, text)
            label.set_css_classes({"draft": ["draft"], "error": ["error"]}.get(style, []))
            marked = name == chosen and len(self.cells) > 1
            (cell.add_css_class if marked else cell.remove_css_class)("chosen")

    def _on_pick(self, _button, name: str) -> None:
        if name == self._document.chosen(self._row):
            return
        self.close_editor(keep=True)
        self._document.pick(self._row, name)
        self.refresh()
        self._changed(self._row)

    def _on_press(self, _gesture, presses: int, _x, _y, name: str) -> None:
        if presses == 2 and self._document.chosen(self._row) == name:
            self.open_editor()

    def open_editor(self) -> None:
        if self._document.chosen(self._row) is None or self._editor_box.get_visible():
            return
        self.editor.get_buffer().set_text(self._document.text(self._row))
        self._editor_box.set_visible(True)
        self.editor.grab_focus()

    def close_editor(self, keep: bool) -> None:
        """Hide the editor, first saving its text if `keep`."""
        if not self._editor_box.get_visible():
            return
        self._editor_box.set_visible(False)
        if keep:
            buffer = self.editor.get_buffer()
            self._document.edit(self._row, buffer.get_text(*buffer.get_bounds(), False))
            self.refresh()
            self._changed(self._row)

    def _on_restore(self, _button) -> None:
        self.close_editor(keep=False)
        self._document.edit(self._row, None)
        self.refresh()
        self._changed(self._row)

    def _on_key(self, _controller, key: int, _code, state) -> bool:
        if key == Gdk.KEY_Escape:
            self.close_editor(keep=False)
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and (
                state & Gdk.ModifierType.CONTROL_MASK):
            self.close_editor(keep=True)
        else:
            return False
        return True


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="S2T", default_width=1100, default_height=760)
        self.state = "idle"  # then loading, listening, finishing, and idle again
        self.document: Document | None = None
        self.session: LiveSession | None = None
        self.recorder: Recorder | None = None
        self.history: History | None = None
        self._history_problem = ""
        try:
            self.history = History()
        except (sqlite3.Error, OSError) as exc:
            self._history_problem = str(exc)
        self.views: dict[int, UtteranceView] = {}
        self._closing = False
        self._follow = True
        self._begin = 0.0
        self._columns: dict[str, tuple[Gtk.Label, Gtk.Button]] = {}
        self._levels: dict[str, Gtk.LevelBar] = {}
        self._build()
        self._set_state("idle")
        self.connect("close-request", self._on_close)
        if self._history_problem:
            self._toast(f"Transcripts are not saved: {self._history_problem}")

    # Building the window

    def _build(self) -> None:
        self.main_button = Gtk.Button()
        self.main_button.connect("clicked", self._on_main_button)
        self.source = dropdown((name for name, _ in SOURCES), "What to transcribe")
        self.language = dropdown((name for name, _ in LANGUAGES), "Spoken language")
        self.settings = Gtk.MenuButton(icon_name="emblem-system-symbolic",
                                       tooltip_text="Devices and history",
                                       popover=self._build_settings())
        header = Adw.HeaderBar()
        for widget in (self.main_button, self.source, self.language):
            header.pack_start(widget)
        header.pack_end(self.settings)
        self.history_button = Gtk.Button(icon_name="document-open-recent-symbolic",
                                         tooltip_text="Past transcripts",
                                         visible=self.history is not None)
        self.history_button.connect("clicked", lambda _: self.show_history())
        header.pack_end(self.history_button)
        self._status = Gtk.Label(css_classes=["dim-label", "numeric"])
        self._spinner = Adw.Spinner(visible=False)
        self._level_box = Gtk.Box(spacing=8)
        for widget in (self._status, self._spinner, self._level_box):
            header.pack_end(widget)

        self._headings = Gtk.Box(spacing=8, homogeneous=True, margin_start=20,
                                 margin_end=20, margin_top=6, margin_bottom=6)
        self._list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                             margin_start=12, margin_end=12, margin_bottom=12)
        self._scroller = Gtk.ScrolledWindow(child=self._list, vexpand=True,
                                            hscrollbar_policy=Gtk.PolicyType.NEVER)
        position = self._scroller.get_vadjustment()
        position.connect("value-changed", self._on_scrolled)
        position.connect("changed", self._on_grown)
        compare = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        compare.append(self._headings)
        compare.append(self._scroller)

        self.transcript = Gtk.TextView(editable=False, cursor_visible=False,
                                       wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=12,
                                       right_margin=12, top_margin=8, bottom_margin=8,
                                       pixels_below_lines=4)
        self._copy = Gtk.Button(label="Copy", tooltip_text="Copy the transcript")
        self._copy.connect("clicked", lambda _: self.copy())
        self._export = Gtk.Button(label="Export…", tooltip_text="Save as .srt or .txt (Ctrl+S)")
        self._export.connect("clicked", lambda _: self.export())
        bar = Gtk.Box(spacing=8, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        bar.append(Gtk.Label(label="Transcript", css_classes=["heading"], hexpand=True,
                             xalign=0))
        bar.append(self._copy)
        bar.append(self._export)
        final = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        final.append(bar)
        final.append(Gtk.ScrolledWindow(child=self.transcript, vexpand=True,
                                        min_content_height=90))

        panes = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=compare,
                          end_child=final, position=470, shrink_start_child=False,
                          shrink_end_child=False, resize_end_child=False)
        self._empty = Adw.StatusPage(icon_name="audio-input-microphone-symbolic")
        self._pages = Gtk.Stack()
        self._pages.add_named(self._empty, "empty")
        self._pages.add_named(panes, "compare")
        self._toasts = Adw.ToastOverlay(child=self._pages)
        view = Adw.ToolbarView(content=self._toasts)
        view.add_top_bar(header)
        self.set_content(view)

        # Before the widgets inside, as a text field would insert the file's name.
        drop = Gtk.DropTarget(actions=Gdk.DragAction.COPY,
                              propagation_phase=Gtk.PropagationPhase.CAPTURE)
        drop.set_gtypes([Gdk.FileList])
        drop.connect("accept", self._on_drag)
        drop.connect("enter", self._on_drag_enter)
        drop.connect("leave", lambda _: self._pages.remove_css_class("dropping"))
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)

        save = Gio.SimpleAction(name="export")
        save.connect("activate", lambda *_: self.export())
        self.add_action(save)
        self.get_application().set_accels_for_action("win.export", ["<Control>s"])

    def _build_settings(self) -> Gtk.Popover:
        self._devices: dict[str, tuple[Gtk.DropDown, list[str | None]]] = {}
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=8,
                      margin_bottom=8, margin_start=8, margin_end=8)
        for kind, title in (("mic", "Microphone (Me)"), ("system", "System audio (Them)")):
            box.append(Gtk.Label(label=title, xalign=0, css_classes=["heading"]))
            choice = dropdown(["Default"], title)
            self._devices[kind] = (choice, [None])
            box.append(choice)
        self._problem = Gtk.Label(xalign=0, wrap=True, max_width_chars=40, visible=False,
                                  css_classes=["error"])
        box.append(self._problem)
        if self.history is not None:
            keep = Gtk.CheckButton(label="Save transcripts in the history", margin_top=8,
                                   active=self.history.enabled,
                                   tooltip_text="Only on this computer, without the audio")
            keep.connect("toggled", self._on_keep_history)
            box.append(keep)
            self.keep_history = keep
        popover = Gtk.Popover(child=box)
        popover.connect("show", lambda _: self._refresh_settings())
        return popover

    def _refresh_settings(self) -> None:
        try:
            devices = list_devices()
        except CaptureError as exc:
            devices = []
            self._toast(str(exc))
        for kind, (choice, names) in self._devices.items():
            before = names[choice.get_selected()]
            found = [d for d in devices if d.kind == kind]
            names[:] = [None, *(d.name for d in found)]
            choice.set_model(Gtk.StringList.new(["Default", *(d.description for d in found)]))
            choice.set_selected(names.index(before) if before in names else 0)
        problem = Engine().problem()
        self._problem.set_text(f"Speech engine: {problem}" if problem else "")
        self._problem.set_visible(bool(problem))

    # Messages

    def _toast(self, text: str) -> None:
        self._toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=6))

    def _alert(self, title: str, text: str) -> None:
        dialog = Adw.AlertDialog(heading=title, body=text)
        dialog.add_response("ok", "OK")
        dialog.present(self)

    def _confirm(self, title: str, text: str, action: str, then) -> None:
        dialog = Adw.AlertDialog(heading=title, body=text)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("go", action)
        dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _, answer: then() if answer == "go" else None)
        dialog.present(self)

    # Running a session

    def _set_state(self, state: str) -> None:
        self.state = state
        text, icon, style = {
            "idle": ("Start", "media-record-symbolic", "suggested-action"),
            "loading": ("Loading…", "content-loading-symbolic", "suggested-action"),
            "listening": ("Stop", "media-playback-stop-symbolic", "destructive-action"),
            "finishing": ("Stop now", "media-playback-stop-symbolic", "destructive-action"),
        }[state]
        self.main_button.set_child(Adw.ButtonContent(label=text, icon_name=icon))
        self.main_button.set_css_classes([style])
        self.main_button.set_sensitive(state != "loading")
        for widget in (self.source, self.language, self.settings, self.history_button):
            widget.set_sensitive(state == "idle")
        self._spinner.set_visible(state in ("loading", "finishing"))
        self._level_box.set_visible(state == "listening")
        if state == "loading":
            self._status.set_text("Loading")
        elif state == "finishing":
            self._status.set_text("Finishing")
        elif state == "idle":
            self._status.set_text("")
        self._empty.set_title({"idle": "Ready", "loading": "Loading the speech engine"}.get(
            state, "Listening"))
        self._empty.set_description(
            "Choose what to transcribe, then press Start. Or drop a file here." if state == "idle"
            else "This can take a moment." if state == "loading"
            else "The text appears here as soon as someone speaks.")
        self._refresh_transcript()

    def _on_main_button(self, _button) -> None:
        if self.state == "idle":
            self._finish_edits()
            self._unless_lost("Start over?", "Start over", self._choose_source)
        elif self.state == "listening":
            self._set_state("finishing")
            self.session.stop()
        elif self.state == "finishing":
            self.main_button.set_sensitive(False)
            threading.Thread(target=self.session.close, daemon=True).start()

    def _is_at_risk(self) -> bool:
        """Whether there is text that is neither exported nor in the history."""
        return (self.document is not None and self.document.unsaved
                and not self.recorder.is_keeping)

    def _unless_lost(self, title: str, action: str, then) -> None:
        if self._is_at_risk():
            self._confirm(title, "The current transcript is not exported and will be lost.",
                          action, then)
        else:
            then()

    def _choose_source(self) -> None:
        kinds = SOURCES[self.source.get_selected()][1]
        if kinds:
            source = "both" if len(kinds) == 2 else kinds[0]
            chosen = {k: names[choice.get_selected()]
                      for k, (choice, names) in self._devices.items()}
            self.start(lambda: [live_stream(k, chosen[k]) for k in kinds], source)
            return

        def opened(dialog, answer):
            try:
                path = dialog.open_finish(answer).get_path()
            except GLib.Error:
                return  # cancelled
            self._open_file(path)

        Gtk.FileDialog(title="Choose audio or video").open(self, None, opened)

    def _open_file(self, path: str | None) -> None:
        if path is None:
            self._alert("Cannot open the file", "Choose a file on this computer.")
        else:
            self.start(lambda: [file_stream(path)], Path(path).name)

    # Dropping a file on the window

    def _on_drag(self, target: Gtk.DropTarget, drop: Gdk.Drop) -> bool:
        return self.state == "idle" and drop.get_formats().contain_gtype(Gdk.FileList)

    def _on_drag_enter(self, _target, _x: float, _y: float) -> Gdk.DragAction:
        self._pages.add_css_class("dropping")
        return Gdk.DragAction.COPY

    def _on_drop(self, _target, files: Gdk.FileList, _x: float, _y: float) -> bool:
        self._pages.remove_css_class("dropping")
        files = files.get_files()
        if self.state != "idle" or not files:
            return False
        if len(files) > 1:
            self._alert("One file at a time", "Drop a single audio or video file.")
            return False
        path = files[0].get_path()
        if path is not None and Path(path).is_dir():
            self._alert("Cannot open a folder", "Drop a single audio or video file.")
            return False
        self._finish_edits()

        def go():
            self.source.set_selected(FILE)
            self._open_file(path)

        self._unless_lost("Start over?", "Start over", go)
        return True

    def start(self, make_streams, source: str) -> None:
        language = LANGUAGES[self.language.get_selected()][1]
        self._about = (source, language or "auto")
        self._set_document(None)
        self._set_state("loading")

        def load():  # takes a while, so not in the window's own thread
            try:
                session = LiveSession(Engine(), language, make_streams())
                session.__enter__()
            except (CaptureError, EngineError) as exc:
                GLib.idle_add(self._on_load_failed, str(exc))
            except Exception as exc:
                GLib.idle_add(self._on_load_failed, f"{type(exc).__name__}: {exc}")
            else:
                GLib.idle_add(self._on_loaded, session)

        threading.Thread(target=load, daemon=True).start()

    def _on_load_failed(self, reason: str) -> None:
        self._set_state("idle")
        if self._closing:
            self._quit()
        else:
            self._alert("Could not start", reason)

    def _on_loaded(self, session: LiveSession) -> None:
        self.session = session
        if self._closing:
            self._quit()
            return
        document = Document(session.labels)
        self._set_document(document, tuple(session.levels))
        history = self.history if self.history and self.history.enabled else None
        self.recorder = Recorder(history, document, *self._about)
        self._begin = time.monotonic()
        self._set_state("listening")
        GLib.timeout_add(100, self._poll)

    def _set_document(self, document: Document | None, speakers: tuple[str, ...] = ()) -> None:
        self.document = document
        self.views = {}
        self._columns = {}
        self._levels = {}
        self._follow = True
        for box in (self._list, self._headings, self._level_box):
            while child := box.get_first_child():
                box.remove(child)
        self._pages.set_visible_child_name("empty")
        if document is None:
            return
        # Only transcripts from when there were several engines have versions to compare.
        several = len(document.labels) > 1
        self._headings.set_visible(several)
        for name in document.labels if several else ():
            title = Gtk.Label(label=name, css_classes=["heading"], hexpand=True, xalign=0,
                              ellipsize=Pango.EllipsizeMode.END)
            use = Gtk.Button(label="Use for all", css_classes=["flat"],
                             tooltip_text=f"Use {name} everywhere except in edited text")
            use.connect("clicked", self._on_use_for_all, name)
            column = Gtk.Box(spacing=6)
            column.append(title)
            column.append(use)
            self._headings.append(column)
            self._columns[name] = (title, use)
        self._refresh_columns()
        for speaker in speakers:
            bar = Gtk.LevelBar(valign=Gtk.Align.CENTER, width_request=70)
            self._level_box.append(Gtk.Label(label=speaker, css_classes=["caption"]))
            self._level_box.append(bar)
            self._levels[speaker] = bar

    def _poll(self) -> bool:
        """Show what arrived since the last time. Returns whether to go on."""
        if self._closing:
            return False
        changed: dict[int, Row] = {}
        finals: dict[int, Row] = {}
        ended = False
        try:
            for _ in range(200):  # at most, to keep the window responsive
                result = self.session.get(timeout=0)
                if result is None:
                    ended = True
                    break
                row = self.document.add(result)
                changed[row.id] = row
                if result.final:
                    finals[row.id] = row
        except queue.Empty:
            pass
        for row in changed.values():
            self._show_row(row)
        self._save(list(finals.values()))
        if changed:
            self._refresh_columns()
            self._refresh_transcript()
        if self.state == "listening":
            self._status.set_text(clock(time.monotonic() - self._begin))
            for speaker, db in self.session.levels.items():
                self._levels[speaker].set_value(max(0.0, 1 - db / METER_FLOOR_DB))
        if ended:
            self._on_ended()
        return not ended

    def _show_row(self, row: Row) -> None:
        if view := self.views.get(row.id):
            view.refresh()
            return
        view = UtteranceView(self.document, row, self._on_row_changed)
        place = self.document.rows.index(row)
        before = self.views[self.document.rows[place - 1].id] if place else None
        self._list.insert_child_after(view, before)
        self.views[row.id] = view
        self._pages.set_visible_child_name("compare")

    def _on_ended(self) -> None:
        session, self.session = self.session, None
        session.close()
        self.document.finished = True
        for view in self.views.values():
            view.refresh()
        self._set_state("idle")
        if session.capture_error:
            self._alert("The audio stopped", str(session.capture_error))
        elif not self.document.rows:
            self._toast("No speech was heard")

    def _save(self, rows: list[Row]) -> None:
        if rows and self.recorder.is_keeping:
            self.recorder.save(rows)
            if self.recorder.problem:
                self._toast(f"No longer saved in the history: {self.recorder.problem}")

    # The transcript

    def _on_row_changed(self, row: Row) -> None:
        self._save([row])
        self._refresh_transcript()

    def _on_use_for_all(self, _button, name: str) -> None:
        self.document.use_for_all(name)
        self._save(self.document.rows)
        for view in self.views.values():
            view.refresh()
        self._refresh_columns()
        self._refresh_transcript()

    def _refresh_columns(self) -> None:
        for name, (title, use) in self._columns.items():
            title.set_text(self.document.heading(name))
            use.set_sensitive(name != self.document.default)
            use.set_label("In use" if name == self.document.default else "Use for all")

    def _refresh_transcript(self) -> None:
        text = self.document.to_txt(isolate=True) if self.document else ""
        buffer = self.transcript.get_buffer()
        if buffer.get_text(*buffer.get_bounds(), False) != text:
            buffer.set_text(text)
            if self._follow:
                mark = buffer.create_mark(None, buffer.get_end_iter(), False)
                self.transcript.scroll_mark_onscreen(mark)
                buffer.delete_mark(mark)
        for button in (self._copy, self._export):
            button.set_sensitive(bool(text))

    def _finish_edits(self) -> None:
        for view in self.views.values():
            view.close_editor(keep=True)

    def copy(self) -> None:
        self._finish_edits()
        self.get_clipboard().set(self.document.to_txt())
        self.document.unsaved = False
        self._toast("Transcript copied")

    def export(self) -> None:
        if not self._export.get_sensitive():
            return
        self._finish_edits()

        def chosen(dialog, answer):
            try:
                path = dialog.save_finish(answer).get_path()
            except GLib.Error:
                return  # cancelled
            if path is None:
                self._alert("Cannot save there", "Choose a folder on this computer.")
            else:
                self.save(Path(path))

        Gtk.FileDialog(title="Export transcript", initial_name="transcript.srt").save(
            self, None, chosen)

    def save(self, path: Path) -> None:
        """Write .srt with times, or plain text for any other name."""
        srt = path.suffix.lower() == ".srt"
        try:
            path.write_text(self.document.to_srt() if srt else self.document.to_txt(),
                            encoding="utf-8")
        except OSError as exc:
            self._alert("Could not save", str(exc))
            return
        self.document.unsaved = False
        self._toast(f"Saved {path.name}")

    # Past transcripts

    def _on_keep_history(self, button: Gtk.CheckButton) -> None:
        try:
            self.history.enabled = button.get_active()
        except sqlite3.Error as exc:
            self._toast(f"Could not change the history: {exc}")

    def show_history(self) -> None:
        self._finish_edits()
        try:
            sessions = self.history.sessions()
        except sqlite3.Error as exc:
            self._alert("Cannot read the history", str(exc))
            return
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title="Transcripts")
        page.add(group)
        dialog = Adw.Dialog(title="History", content_width=620, content_height=560)
        self.history_rows: dict[int, tuple[Adw.ActionRow, Gtk.Button]] = {}
        for s in sessions:
            sentences = "1 sentence" if s.sentences == 1 else f"{s.sentences} sentences"
            about = (f"{s.started:%d %B %Y, %H:%M}  ·  {SOURCE_NAMES.get(s.source, s.source)}"
                     f"  ·  {LANGUAGE_NAMES.get(s.language, s.language)}  ·  {sentences}")
            row = Adw.ActionRow(use_markup=False, title_lines=1, activatable=True)
            row.set_title(s.preview or "(no speech found)")
            row.set_subtitle(about)
            delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                css_classes=["flat"], tooltip_text="Delete")
            row.add_suffix(delete)
            row.connect("activated", self._on_open_session, s.id, dialog)
            delete.connect("clicked", self._on_delete_session, s.id, group, row)
            group.add(row)
            self.history_rows[s.id] = (row, delete)
        if not sessions:
            group.set_description("Nothing here yet.")
        view = Adw.ToolbarView(content=page)
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)
        dialog.present(self)

    def _on_open_session(self, _row, id: int, dialog: Adw.Dialog) -> None:
        dialog.close()
        self._unless_lost("Open another transcript?", "Open", lambda: self.open_session(id))

    def open_session(self, id: int) -> None:
        try:
            document = self.history.load(id)
        except sqlite3.Error as exc:
            self._alert("Cannot open the transcript", str(exc))
            return
        if document is None:
            self._toast("This transcript was deleted")
            return
        self._set_document(document)
        self.recorder = Recorder(self.history, document, "", "", id)
        for row in document.rows:
            self._show_row(row)
        self._refresh_transcript()

    def _on_delete_session(self, _button, id: int, group, row) -> None:
        def delete():
            try:
                self.history.delete(id)
            except sqlite3.Error as exc:
                self._toast(f"Could not delete: {exc}")
                return
            group.remove(row)
            if self.recorder and self.recorder.id == id:
                self.recorder.stop()  # it is still open here, but no longer saved
                self.document.unsaved = True

        self._confirm("Delete this transcript?", "It cannot be brought back.", "Delete", delete)

    # Following new text, unless the user scrolled up

    def _on_scrolled(self, position: Gtk.Adjustment) -> None:
        end = position.get_upper() - position.get_page_size()
        self._follow = position.get_value() >= end - 40

    def _on_grown(self, position: Gtk.Adjustment) -> None:
        # Do not scroll away from a text that is being edited.
        if self._follow and not isinstance(self.get_focus(), Gtk.TextView):
            position.set_value(position.get_upper() - position.get_page_size())

    # Closing

    def _on_close(self, _window) -> bool:
        self._finish_edits()
        if self.state != "idle" or self._is_at_risk():
            if self.state == "loading":
                text = "The speech engine is still loading."
            elif self._is_at_risk():
                text = "The current transcript is not exported and will be lost."
            else:
                text = "What was not transcribed yet will be lost."
            self._confirm("Close S2T?", text, "Close", self.shut_down)
            return True
        return False

    def shut_down(self) -> None:
        """Close the window, but keep running until the engine is stopped."""
        if self._closing:
            return
        self._closing = True
        self.get_application().hold()
        self.set_visible(False)
        if self.state != "loading":  # otherwise it continues when loading is done
            self._quit()

    def _quit(self) -> None:
        def stop():
            if self.session is not None:
                self.session.close()
            GLib.idle_add(self.get_application().quit)

        threading.Thread(target=stop, daemon=True).start()


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id="local.s2t.App")
        self.window: Window | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        style = Gtk.CssProvider()
        style.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        for number in (signal.SIGINT, signal.SIGTERM):
            GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, number, self._on_signal)

    def do_activate(self) -> None:
        if self.window is None:
            self.window = Window(self)
        self.window.present()

    def _on_signal(self) -> bool:
        if self.window is None:
            self.quit()
        else:
            self.window.shut_down()
        return True


def main() -> int:
    if Gdk.Display.get_default() is None:
        raise EngineError("the desktop app needs a graphical session; use `s2t live` here")
    return App().run([])
