"""Toolbar commands: Import KiCad Board and Reload KiCad Board."""

import os

import FreeCAD
import FreeCADGui

from . import board, kicad_cli

try:
    from PySide import QtCore, QtWidgets
except ImportError:  # very old FreeCAD
    from PySide2 import QtCore, QtWidgets

ICON_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Resources", "icons")
TOOLBAR_PARAM = "User parameter:BaseApp/Workbench/Global/Toolbar"
TOOLBAR_GROUP = "kifetch"
TOOLBAR_NAME = "kifetch"
COMMANDS = ["Kifetch_Import", "Kifetch_Reload"]
RETIRED_COMMANDS = ["Kifetch_RepairLinks"]
TOOLBAR_VERSION = 3


def _icon(name):
    return os.path.join(ICON_DIR, name)


def _main_window():
    return FreeCADGui.getMainWindow()


def _show_error(title, err):
    FreeCAD.Console.PrintError("kifetch: {}\n".format(err))
    QtWidgets.QMessageBox.critical(_main_window(), title, str(err))


def _status(text):
    FreeCAD.Console.PrintMessage("kifetch: {}\n".format(text))
    try:
        _main_window().statusBar().showMessage(text, 8000)
    except Exception:
        pass


def _ensure_cli():
    """Return the kicad-cli path. Ask the user to locate it when it isn't found."""
    cli = board.find_cli()
    if cli:
        return cli
    QtWidgets.QMessageBox.information(
        _main_window(),
        "Locate kicad-cli",
        "kicad-cli was not found in the usual places.\n\n"
        "It is installed with KiCad 7 and newer. Pick the kicad-cli program in the next window.",
    )
    path, _filter = QtWidgets.QFileDialog.getOpenFileName(_main_window(), "Locate kicad-cli")
    if not path:
        return None
    board.set_cli(path)
    return path


class _Busy(object):
    """Show a wait cursor and a status message while a slow step runs."""

    def __init__(self, text):
        self.text = text

    def __enter__(self):
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            bar = _main_window().statusBar()
            bar.showMessage(self.text)
            bar.repaint()  # draw the message now, since the next step blocks the window
        except Exception:
            pass

    def __exit__(self, *_exc):
        QtWidgets.QApplication.restoreOverrideCursor()
        return False


class ImportOptionsDialog(QtWidgets.QDialog):
    """Options for a new board import. Choices are remembered for next time."""

    def __init__(self, board_file, options, known_flags, parent=None, replace_label=None, note=None):
        super(ImportOptionsDialog, self).__init__(parent)
        self.setWindowTitle("Import KiCad Board")
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel(os.path.basename(board_file)))
        if note:
            layout.addWidget(QtWidgets.QLabel(note))

        self.replace = None
        if replace_label:
            self.replace = QtWidgets.QCheckBox("Replace the selected object: {}".format(replace_label))
            self.replace.setToolTip(
                "The new board takes over from the selected object. It gets the same name,\n"
                "placement, and place in the tree, and links to the old object keep working.\n"
                "The selected object and everything inside it are deleted."
            )
            self.replace.setChecked(True)
            layout.addWidget(self.replace)

        self.separate = QtWidgets.QCheckBox("Keep each component as a separate object")
        self.separate.setToolTip(
            "Off: the board becomes one object, which is the most stable choice for reloading.\n"
            "On: each component is its own object that can be hidden or selected."
        )
        self.separate.setChecked(options.get("Mode") == board.MODE_COMPONENTS)
        layout.addWidget(self.separate)

        self.boxes = {}
        for name, flag, _default, label, tooltip in board.OPTIONS:
            box = QtWidgets.QCheckBox(label)
            supported = flag in known_flags
            box.setEnabled(supported)
            box.setChecked(bool(options.get(name)) and supported)
            box.setToolTip(tooltip if supported else "This KiCad version does not have this option.")
            layout.addWidget(box)
            self.boxes[name] = box

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Origin"))
        self.origin = QtWidgets.QComboBox()
        self.origin.addItems(board.ORIGINS)
        self.origin.setCurrentIndex(max(0, board.ORIGINS.index(options.get("Origin", board.ORIGINS[0]))))
        row.addWidget(self.origin, 1)
        layout.addLayout(row)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def options(self):
        result = {name: box.isChecked() for name, box in self.boxes.items()}
        result["Origin"] = self.origin.currentText()
        result["Mode"] = board.MODE_COMPONENTS if self.separate.isChecked() else board.MODE_MERGED
        return result

    def replace_selected(self):
        return self.replace is not None and self.replace.isChecked()


class ImportCommand(object):
    def GetResources(self):
        return {
            "Pixmap": _icon("kifetch_import.svg"),
            "MenuText": "Import KiCad Board",
            "ToolTip": "Import a .kicad_pcb file with colors. The board remembers its file, so it can be reloaded later.",
        }

    def IsActive(self):
        return True

    def Activated(self):
        cli = _ensure_cli()
        if not cli:
            return
        p = board.params()
        start = p.GetString("LastFolder", "")
        doc = FreeCAD.ActiveDocument
        if doc is not None and doc.FileName and not start:
            start = os.path.dirname(doc.FileName)
        path, _filter = QtWidgets.QFileDialog.getOpenFileName(
            _main_window(), "Import KiCad Board", start, "KiCad board (*.kicad_pcb)"
        )
        if not path:
            return
        p.SetString("LastFolder", os.path.dirname(path))
        try:
            known = kicad_cli.supported_flags(cli)
        except kicad_cli.KiCadCliError as err:
            _show_error("Import KiCad Board", err)
            return
        existing = board.board_for_file(doc, path) if doc is not None else None
        selected = None
        if doc is not None and existing is None:
            picked = [o for o in FreeCADGui.Selection.getSelection(doc.Name) if o.Document is doc]
            if len(picked) == 1:
                selected = board.board_for(picked[0])
                if selected is None or selected.Document is not doc:
                    selected = picked[0]
        note = None
        if existing is not None:
            note = "This board is already in the document. It will be reloaded, not added again."
        dialog = ImportOptionsDialog(
            path, board.default_options(), known, _main_window(),
            replace_label=selected.Label if selected is not None else None, note=note,
        )
        if not dialog.exec_():
            return
        options = dialog.options()
        board.save_default_options(options)
        if doc is None:
            doc = FreeCAD.newDocument()
        replace = selected if dialog.replace_selected() else None
        try:
            with _Busy("Exporting the board from KiCad..."):
                obj = board.import_board(doc, path, options, cli, replace=replace)
        except Exception as err:
            _show_error("Import KiCad Board", err)
            return
        if existing is not None:
            _status("'{}' was already in this document, so it was reloaded.".format(obj.Label))
        elif replace is not None:
            _status("Imported '{}' in place of the selected object.".format(obj.Label))
        else:
            _status("Imported '{}'.".format(obj.Label))
        try:
            FreeCADGui.SendMsgToActiveView("ViewFit")
        except Exception:
            pass


class ReloadCommand(object):
    def GetResources(self):
        return {
            "Pixmap": _icon("kifetch_reload.svg"),
            "MenuText": "Reload KiCad Board",
            "ToolTip": "Reload the selected KiCad boards from their .kicad_pcb files, "
                       "and fix broken links to boards in the open documents. "
                       "A board selected inside an assembly is reloaded in its own document. "
                       "With nothing selected, every board in the document is reloaded. "
                       "In an assembly with no boards of its own, every board it links to is reloaded.",
        }

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None

    def Activated(self):
        doc = FreeCAD.ActiveDocument
        # Fix broken links first, so the boards behind them can be found below.
        repaired, unclear = [], []
        try:
            repaired, unclear = board.repair_links()
        except Exception as err:
            FreeCAD.Console.PrintWarning("kifetch: could not check for broken links: {}\n".format(err))
        for _link, text in repaired:
            FreeCAD.Console.PrintMessage("kifetch: repaired link {}\n".format(text))
        for _link, text in unclear:
            FreeCAD.Console.PrintWarning("kifetch: broken link left alone, {}\n".format(text))
        targets = []
        for selected in FreeCADGui.Selection.getSelection():
            found = board.board_for(selected)
            if found is not None and found not in targets:
                targets.append(found)
        if not targets:
            targets = board.boards_in(doc)
        if not targets:
            targets = board.linked_boards(doc)
        if not targets and repaired:
            _status(self._summary([], repaired, unclear, doc, []))
            return
        if not targets:
            QtWidgets.QMessageBox.information(
                _main_window(),
                "Reload KiCad Board",
                "This document has no boards that were imported with Import KiCad Board, "
                "and it does not link to any.",
            )
            return
        cli = _ensure_cli()
        if not cli:
            return
        done = []
        errors = []
        with _Busy("Reloading {} from KiCad...".format("1 board" if len(targets) == 1 else "{} boards".format(len(targets)))):
            for target in targets:
                try:
                    board.reload_board(target, cli)
                    done.append(target.Label)
                except Exception as err:
                    errors.append("{}: {}".format(target.Label, err))
        if done or repaired:
            _status(self._summary(done, repaired, unclear, doc, targets))
        if errors:
            _show_error("Reload KiCad Board", "\n\n".join(errors))


    @staticmethod
    def _summary(done, repaired, unclear, doc, targets):
        parts = []
        if done:
            parts.append("Reloaded {}.".format(", ".join("'{}'".format(label) for label in done)))
        if repaired:
            parts.append("Repaired {} broken board link{}.".format(len(repaired), "" if len(repaired) == 1 else "s"))
        if unclear:
            parts.append("{} broken link{} left alone, see the report view.".format(
                len(unclear), " was" if len(unclear) == 1 else "s were"))
        changed = set(t.Document.Label for t in targets if t.Document is not doc)
        changed.update(link.Document.Label for link, _text in repaired if link.Document is not doc)
        if changed:
            parts.append("Also save: {}.".format(", ".join(sorted(changed))))
        return " ".join(parts)


def register():
    FreeCADGui.addCommand("Kifetch_Import", ImportCommand())
    FreeCADGui.addCommand("Kifetch_Reload", ReloadCommand())


def ensure_toolbar():
    """Add a toolbar that is shown in every workbench.

    The toolbar is created once. After that it belongs to the user: it can be
    changed or removed in Tools > Customize > Toolbars and will not come back.
    """
    p = board.params()
    _migrate_old_name(p)
    toolbars = FreeCAD.ParamGet(TOOLBAR_PARAM)
    if p.GetBool("ToolbarCreated", False):
        # Buttons added in a later version go onto the toolbar once, if the
        # user still has the toolbar.
        if p.GetInt("ToolbarVersion", 1) < TOOLBAR_VERSION:
            if toolbars.HasGroup(TOOLBAR_GROUP):
                group = toolbars.GetGroup(TOOLBAR_GROUP)
                for command in COMMANDS:
                    if not group.GetString(command, ""):
                        group.SetString(command, "FreeCAD")
                for command in RETIRED_COMMANDS:
                    if group.GetString(command, ""):
                        group.RemString(command)
            p.SetInt("ToolbarVersion", TOOLBAR_VERSION)
        return
    group = toolbars.GetGroup(TOOLBAR_GROUP)
    group.SetString("Name", TOOLBAR_NAME)
    group.SetBool("Active", True)
    for command in COMMANDS:
        group.SetString(command, "FreeCAD")
    p.SetBool("ToolbarCreated", True)
    p.SetInt("ToolbarVersion", TOOLBAR_VERSION)


def _migrate_old_name(p):
    """Clean up after the addon's earlier name, "KiCad Reload".

    The old toolbar points at commands that no longer exist, so it is removed.
    A kicad-cli location picked under the old name is carried over.
    """
    toolbars = FreeCAD.ParamGet(TOOLBAR_PARAM)
    if toolbars.HasGroup("KiCadReload"):
        toolbars.RemGroup("KiCadReload")
    preferences = FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod")
    if preferences.HasGroup("KiCadReload"):
        old_cli = preferences.GetGroup("KiCadReload").GetString("KiCadCliPath", "")
        if old_cli and not p.GetString("KiCadCliPath", ""):
            p.SetString("KiCadCliPath", old_cli)
        preferences.RemGroup("KiCadReload")
