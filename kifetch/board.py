"""Importing a KiCad board into FreeCAD and reloading it in place.

A board is exported to STEP by kicad-cli, and the STEP file is read by
FreeCAD's own importer so that colors come along.

There are two kinds of board object:

* Merged: one Part::Feature that holds the whole board, with a color per
  face. A reload replaces its shape and colors. The object itself, its name
  and its placement stay the same.
* Components: an App::Part that holds one object per component. A reload
  replaces the objects inside it. The App::Part itself stays the same.

Both are plain FreeCAD objects with extra properties, so a document that
contains them still opens on a computer without this addon.
"""

import datetime
import os
import re
import shutil
import tempfile

import FreeCAD

from . import kicad_cli

PARAM_PATH = "User parameter:BaseApp/Preferences/Mod/kifetch"
GROUP = "KiCad Board"

MODE_MERGED = "Merged"
MODE_COMPONENTS = "Components"

ORIGINS = ["Board default", "Grid origin", "Drill origin"]
ORIGIN_FLAGS = {"Grid origin": "--grid-origin", "Drill origin": "--drill-origin"}

# (property name, kicad-cli flag, default, label, tooltip)
OPTIONS = [
    ("SubstituteModels", "--subst-models", True, "Substitute STEP models for VRML models",
     "When a footprint only lists a VRML model, use the STEP model with the same name."),
    ("BoardOnly", "--board-only", False, "Board only, no components",
     "Leave out all component models."),
    ("SkipDNP", "--no-dnp", False, "Skip components marked Do Not Populate", ""),
    ("SkipUnspecified", "--no-unspecified", False, "Skip components with an unspecified footprint type", ""),
    ("IncludeTracks", "--include-tracks", False, "Include tracks and vias", ""),
    ("IncludePads", "--include-pads", False, "Include pads", ""),
    ("IncludeZones", "--include-zones", False, "Include copper zones", ""),
    ("IncludeInnerCopper", "--include-inner-copper", False, "Include inner copper layers", ""),
    ("IncludeSilkscreen", "--include-silkscreen", False, "Include silkscreen", ""),
    ("IncludeSoldermask", "--include-soldermask", False, "Include soldermask", ""),
]


class KifetchError(Exception):
    """Raised when a board can't be imported or reloaded."""


# ---------------------------------------------------------------- settings

def params():
    return FreeCAD.ParamGet(PARAM_PATH)


def default_options():
    """Return the options used for the next import, as last chosen by the user."""
    p = params()
    options = {name: p.GetBool(name, default) for name, _flag, default, _l, _t in OPTIONS}
    origin = p.GetString("Origin", ORIGINS[0])
    options["Origin"] = origin if origin in ORIGINS else ORIGINS[0]
    options["Mode"] = MODE_COMPONENTS if p.GetBool("SeparateComponents", False) else MODE_MERGED
    return options


def save_default_options(options):
    p = params()
    for name, _flag, _default, _l, _t in OPTIONS:
        if name in options:
            p.SetBool(name, bool(options[name]))
    p.SetString("Origin", options.get("Origin", ORIGINS[0]))
    p.SetBool("SeparateComponents", options.get("Mode") == MODE_COMPONENTS)


def find_cli():
    """Return the kicad-cli path, or None when it can't be found."""
    return kicad_cli.find(params().GetString("KiCadCliPath", ""))


def set_cli(path):
    params().SetString("KiCadCliPath", path)


# ------------------------------------------------------------ board objects

def is_board(obj):
    """True for a board object itself.

    A link to a board is not a board. hasattr() can't be used here, because a
    link also answers for the properties of the object it points at.
    """
    if obj is None:
        return False
    try:
        names = obj.PropertiesList
    except Exception:
        return False
    return "BoardFile" in names and "BoardMode" in names


def boards_in(doc):
    return [o for o in doc.Objects if is_board(o)]


def _board_above(obj):
    seen = set()
    todo = [obj]
    while todo:
        current = todo.pop()
        key = (current.Document.Name, current.Name) if current is not None else None
        if current is None or key in seen:
            continue
        seen.add(key)
        if is_board(current):
            return current
        todo.extend(o for o in current.InList if o.Document is current.Document)
    return None


def board_for(obj):
    """Return the board that `obj` is, sits inside, or links to, or None.

    Links are followed, so selecting a board inside an assembly finds the
    board in its own document.
    """
    if obj is None:
        return None
    found = _board_above(obj)
    if found is not None:
        return found
    try:
        target = obj.getLinkedObject(True)
    except Exception:
        target = None
    if target is not None and target is not obj:
        return _board_above(target)
    return None


def linked_boards(doc):
    """Return the boards that `doc` links to, directly or through other documents.

    This is what a top level assembly uses: its links lead to sub assemblies
    and boards that live in their own documents.
    """
    found = []
    seen = set()
    todo = [doc]
    while todo:
        current = todo.pop()
        if current.Name in seen:
            continue
        seen.add(current.Name)
        for obj in current.Objects:
            if "LinkedObject" not in obj.PropertiesList:
                continue
            try:
                target = obj.getLinkedObject(True)
            except Exception:
                target = None
            if target is None or target is obj:
                continue
            hit = _board_above(target)
            if hit is not None and hit not in found:
                found.append(hit)
            todo.append(target.Document)
    return found


def board_for_file(doc, board_file):
    """Return the board in `doc` that is loaded from `board_file`, or None."""
    for candidate in boards_in(doc):
        try:
            current = resolve_board_file(candidate)
        except KifetchError:
            continue
        if os.path.exists(board_file) and os.path.samefile(current, board_file):
            return candidate
    return None


def _add_properties(obj, mode):
    def add(kind, name, doc, hidden=False, read_only=False):
        if not hasattr(obj, name):
            obj.addProperty(kind, name, GROUP, doc)
            if hidden:
                obj.setEditorMode(name, 2)
            elif read_only:
                obj.setEditorMode(name, 1)

    add("App::PropertyFile", "BoardFile", "The .kicad_pcb file this object is loaded from")
    add("App::PropertyString", "BoardFileRelative",
        "The same file, relative to this FreeCAD document. Used when the document moves to another computer",
        read_only=True)
    add("App::PropertyString", "BoardMode", "Merged: one object. Components: one object per component",
        read_only=True)
    add("App::PropertyString", "LastReload", "When the board was last loaded from KiCad", read_only=True)
    add("App::PropertyStringList", "ImportedObjects", "Objects created by the last reload", hidden=True)
    if not hasattr(obj, "BoardOrigin"):
        obj.addProperty("App::PropertyEnumeration", "BoardOrigin", GROUP, "Which KiCad origin becomes the FreeCAD origin")
        obj.BoardOrigin = ORIGINS
    for name, _flag, _default, label, tooltip in OPTIONS:
        add("App::PropertyBool", name, (label + ". " + tooltip).strip())
    obj.BoardMode = mode


def _apply_options(obj, options):
    for name, _flag, _default, _l, _t in OPTIONS:
        if name in options:
            setattr(obj, name, bool(options[name]))
    origin = options.get("Origin", ORIGINS[0])
    obj.BoardOrigin = origin if origin in ORIGINS else ORIGINS[0]


def _flags_for(obj):
    flags = [flag for name, flag, _d, _l, _t in OPTIONS if getattr(obj, name, False)]
    origin_flag = ORIGIN_FLAGS.get(str(getattr(obj, "BoardOrigin", "")))
    if origin_flag:
        flags.append(origin_flag)
    return flags


def _flags_for_options(options):
    flags = [flag for name, flag, _d, _l, _t in OPTIONS if options.get(name)]
    origin_flag = ORIGIN_FLAGS.get(options.get("Origin", ""))
    if origin_flag:
        flags.append(origin_flag)
    return flags


def resolve_board_file(obj):
    """Return the board file path for `obj`, or raise if it can't be found.

    The absolute path is tried first. If that file is gone, for example
    because the document was opened on another computer, the path relative
    to the FreeCAD document is tried.
    """
    absolute = obj.BoardFile
    if absolute and os.path.isfile(absolute):
        return os.path.abspath(absolute)
    doc_file = obj.Document.FileName
    relative = obj.BoardFileRelative
    if doc_file and relative:
        candidate = os.path.normpath(os.path.join(os.path.dirname(doc_file), relative))
        if os.path.isfile(candidate):
            return candidate
    raise KifetchError(
        "The board file for '{}' was not found:\n{}\n\n"
        "Set the Board File property to the new location and reload again.".format(obj.Label, absolute or "(not set)")
    )


def _remember_board_file(obj, board_file):
    if obj.BoardFile != board_file:
        obj.BoardFile = board_file
    relative = ""
    doc_file = obj.Document.FileName
    if doc_file:
        try:
            relative = os.path.relpath(board_file, os.path.dirname(doc_file)).replace(os.sep, "/")
        except ValueError:
            relative = ""  # different drive on Windows
    if obj.BoardFileRelative != relative:
        obj.BoardFileRelative = relative


# ------------------------------------------------------------- STEP reading

def _import_step(step_file, doc):
    """Read a STEP file into `doc` and return the objects that were created."""
    before = set(o.Name for o in doc.Objects)
    try:
        import ImportGui as importer
    except ImportError:
        import Import as importer  # no GUI: geometry only, no colors
    try:
        importer.insert(step_file, doc.Name, merge=False, useLinkGroup=False)
    except TypeError:
        importer.insert(step_file, doc.Name)  # older FreeCAD without these options
    return [o for o in doc.Objects if o.Name not in before]


def _collect_leaves(obj, parent, leaves, placement_override=None):
    """Walk an imported tree and list (object, global placement) for each solid."""
    own = placement_override if placement_override is not None else getattr(obj, "Placement", FreeCAD.Placement())
    here = parent.multiply(own)
    if obj.isDerivedFrom("App::Link"):
        target = obj.LinkedObject
        if target is not None and target is not obj:
            link_placement = getattr(obj, "LinkPlacement", obj.Placement)
            _collect_leaves(target, parent, leaves, link_placement)
        return
    if hasattr(obj, "Group") and not obj.isDerivedFrom("Part::Feature"):
        for child in obj.Group:
            _collect_leaves(child, here, leaves)
        return
    if obj.isDerivedFrom("Part::Feature") and not obj.Shape.isNull():
        leaves.append((obj, here))


def _face_appearance(obj, face_count):
    """Return ("materials" or "colors", one entry per face) for an object, or None."""
    view = getattr(obj, "ViewObject", None)
    if view is None or face_count == 0:
        return None
    if hasattr(view, "ShapeAppearance"):
        values = list(view.ShapeAppearance)
        kind = "materials"
    elif hasattr(view, "DiffuseColor"):
        values = list(view.DiffuseColor)
        kind = "colors"
    else:
        return None
    if not values:
        return None
    if len(values) != face_count:
        values = [values[0]] * face_count
    return kind, values


def _read_merged(step_file):
    """Read a STEP file and return (compound shape, appearance kind, per face appearance)."""
    import Part

    previous = FreeCAD.ActiveDocument
    try:
        temp = FreeCAD.newDocument("KifetchTemp", hidden=True)
    except TypeError:
        temp = FreeCAD.newDocument("KifetchTemp")
    temp.UndoMode = 0
    try:
        created = _import_step(step_file, temp)
        created_names = set(o.Name for o in created)
        roots = [o for o in created if not any(p.Name in created_names for p in o.InList)]
        leaves = []
        for root in roots:
            _collect_leaves(root, FreeCAD.Placement(), leaves)
        if not leaves:
            raise KifetchError("The STEP file from KiCad has no solids in it.")

        shapes = []
        appearance = []
        kinds = set()
        colors_complete = True
        for obj, placement in leaves:
            shape = obj.Shape.copy()
            shape.Placement = placement
            shapes.append(shape)
            found = _face_appearance(obj, len(shape.Faces))
            if found is None:
                colors_complete = False
            else:
                kinds.add(found[0])
                appearance.extend(found[1])
        compound = Part.makeCompound(shapes)
        if not colors_complete or len(kinds) != 1 or len(appearance) != len(compound.Faces):
            return compound, None, None
        return compound, kinds.pop(), appearance
    finally:
        FreeCAD.closeDocument(temp.Name)
        if previous is not None:
            FreeCAD.setActiveDocument(previous.Name)
            if FreeCAD.GuiUp:
                import FreeCADGui
                try:
                    FreeCADGui.setActiveDocument(previous.Name)
                except Exception:
                    pass


def _update_merged(obj, step_file):
    compound, kind, appearance = _read_merged(step_file)
    placement = obj.Placement
    obj.Shape = compound
    obj.Placement = placement  # setting Shape resets Placement, so put it back
    view = getattr(obj, "ViewObject", None)
    if view is None:
        return
    if kind == "materials":
        view.ShapeAppearance = tuple(appearance)
    elif kind == "colors":
        view.DiffuseColor = appearance
    elif FreeCAD.GuiUp:
        FreeCAD.Console.PrintWarning("kifetch: colors could not be read for '{}'.\n".format(obj.Label))


def _update_components(obj, step_file):
    doc = obj.Document
    # Remove what the previous reload created, children before parents.
    old = [doc.getObject(name) for name in obj.ImportedObjects]
    old = [o for o in old if o is not None]
    for item in sorted(old, key=lambda o: len(o.InListRecursive), reverse=True):
        try:
            doc.removeObject(item.Name)
        except Exception:
            pass
    created = _import_step(step_file, doc)
    created_names = set(o.Name for o in created)
    for item in created:
        if not any(p.Name in created_names for p in item.InList):
            obj.addObject(item)
    obj.ImportedObjects = sorted(created_names)


# ------------------------------------------------------------------ actions

def _export(cli, board_file, flags):
    """Export the board to a STEP file in a new temp folder. Returns (folder, file)."""
    work_dir = tempfile.mkdtemp(prefix="kifetch_")
    step_file = os.path.join(work_dir, "board.step")
    try:
        kicad_cli.export_step(cli, board_file, step_file, flags)
    except kicad_cli.KiCadCliError as err:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise KifetchError(str(err))
    except Exception:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    return work_dir, step_file


def _apply(obj, step_file, board_file):
    if obj.BoardMode == MODE_COMPONENTS:
        _update_components(obj, step_file)
    else:
        _update_merged(obj, step_file)
    _remember_board_file(obj, board_file)
    obj.LastReload = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _require_cli(cli):
    cli = cli or find_cli()
    if not cli:
        raise KifetchError("kicad-cli was not found. KiCad 7 or newer needs to be installed.")
    return cli


def reload_board(obj, cli=None):
    """Export the board from KiCad again and update `obj` in place."""
    if not is_board(obj):
        raise KifetchError("'{}' is not a KiCad board object.".format(getattr(obj, "Label", obj)))
    cli = _require_cli(cli)
    board_file = resolve_board_file(obj)
    doc = obj.Document
    work_dir, step_file = _export(cli, board_file, _flags_for(obj))
    try:
        doc.openTransaction("Reload KiCad Board")
        try:
            _apply(obj, step_file, board_file)
            doc.commitTransaction()
        except Exception:
            doc.abortTransaction()
            raise
        doc.recompute()
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return obj


def _tree(obj):
    """Return `obj` and everything inside it, children before parents."""
    found = []
    for child in getattr(obj, "Group", None) or []:
        found.extend(_tree(child))
    found.append(obj)
    return found


def _users_of(obj):
    """List what points at `obj`, so the same things can point at its replacement.

    Returns (containers, links). `containers` are groups that hold the object.
    `links` are (object, property name) pairs whose link property is the
    object. Objects in other open documents are included.
    """
    inside = set((o.Document.Name, o.Name) for o in _tree(obj))
    containers = []
    links = []
    for user in obj.InList:
        if (user.Document.Name, user.Name) in inside:
            continue
        if obj in (getattr(user, "Group", None) or []):
            containers.append(user)
            continue
        for name in user.PropertiesList:
            if name in ("Group", "OutList", "InList"):
                continue
            try:
                value = user.getPropertyByName(name)
            except Exception:
                continue
            if value is obj:
                links.append((user, name))
    return containers, links


def _remove_tree(obj):
    doc = obj.Document
    for name in [o.Name for o in _tree(obj)]:
        if doc.getObject(name) is not None:
            try:
                doc.removeObject(name)
            except Exception:
                pass


def import_board(doc, board_file, options=None, cli=None, replace=None):
    """Bring a .kicad_pcb file into `doc` and return the board object.

    If `doc` already has a board loaded from the same file, that board is
    reloaded with the new options, so importing twice never makes a copy.

    `replace` is an existing object that the new board takes over from: an
    older import of this board, from this addon or from another tool. The new
    board gets the old object's name, placement, and place in the tree, and
    links to the old object are pointed at the new board. Keeping the name is
    what lets links from documents that are closed right now keep working.
    """
    options = dict(default_options(), **(options or {}))
    board_file = os.path.abspath(board_file)
    if not os.path.isfile(board_file):
        raise KifetchError("Board file not found:\n{}".format(board_file))
    cli = _require_cli(cli)
    mode = options.get("Mode", MODE_MERGED)

    if replace is not None:
        replace = _board_above(replace) or replace
        if replace.Document is not doc:
            raise KifetchError("The object to replace is in a different document.")
    existing = board_for_file(doc, board_file)
    if replace is None or replace is existing:
        if existing is not None and existing.BoardMode == mode:
            _apply_options(existing, options)
            return reload_board(existing, cli)
        if existing is not None:
            replace = existing  # same board, other mode: swap it out and keep its links

    work_dir, step_file = _export(cli, board_file, _flags_for_options(options))
    try:
        doc.openTransaction("Import KiCad Board")
        try:
            name = "Board"
            placement = None
            containers, links = [], []
            if replace is not None:
                name = replace.Name
                placement = getattr(replace, "Placement", None)
                containers, links = _users_of(replace)
                _remove_tree(replace)
            kind = "App::Part" if mode == MODE_COMPONENTS else "Part::Feature"
            obj = doc.addObject(kind, name)
            obj.Label = os.path.splitext(os.path.basename(board_file))[0]
            _add_properties(obj, mode)
            _apply_options(obj, options)
            obj.BoardFile = board_file
            _apply(obj, step_file, board_file)
            if placement is not None:
                obj.Placement = placement
            for container in containers:
                container.addObject(obj)
            for user, prop in links:
                setattr(user, prop, obj)
            doc.commitTransaction()
        except Exception:
            doc.abortTransaction()
            raise
        doc.recompute()
        for other in set(user.Document for user, _prop in links):
            if other is not doc:
                other.recompute()
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return obj


# -------------------------------------------------------------- link repair

def _broken_link_target(link):
    """Return what a broken link wants as (object name, document label, file), or None.

    FreeCAD only reports this as text. The text has two forms: "Link not
    restored" names the document, and "Link broken!" names the file.
    """
    try:
        status = link.getStatusString()
    except Exception:
        return None

    def field(pattern):
        match = re.search(pattern, status)
        return match.group(1).strip() if match else ""

    wanted = field(r"(?:Linked object|Object):[ \t]*(.+)")
    if not wanted:
        return None
    return wanted, field(r"Linked document:[ \t]*(.+)"), field(r"(?:Linked file|File):[ \t]*(.+)")


def _same_file(a, b):
    try:
        if os.path.samefile(a, b):
            return True
    except OSError:
        pass
    return os.path.normcase(os.path.abspath(a)).lower() == os.path.normcase(os.path.abspath(b)).lower()


def _find_open_document(link_doc, label, file_name):
    """Find the open document a broken link refers to, by label or by file."""
    docs = list(FreeCAD.listDocuments().values())
    if label:
        for doc in docs:
            if doc is not link_doc and label in (doc.Label, doc.Name):
                return doc
    if file_name:
        path = file_name
        if not os.path.isabs(path) and link_doc.FileName:
            path = os.path.join(os.path.dirname(link_doc.FileName), path)
        for doc in docs:
            if doc is not link_doc and doc.FileName and _same_file(doc.FileName, path):
                return doc
    return None


def _looks_like_board(name, source, boards):
    """True when a missing object was most likely an earlier import of the board."""
    if re.match(r"(?i)(board|pcb)", name):
        return True
    top_level = [o for o in source.Objects if not o.InList]
    return bool(top_level) and all(o in boards for o in top_level)


def repair_links(docs=None):
    """Point broken links at the board that now lives in the linked document.

    A link breaks when the object it points at was deleted and the board was
    imported again under a new name. For every broken link in the given
    documents (default: all open documents), the linked document is checked.
    If it is open and holds exactly one board, and the missing object looks
    like an earlier import of that board, the link is pointed at the board.
    The link keeps its placement.

    Returns (repaired, skipped). Both are lists of (link, text). Broken links
    that have nothing to do with a board are not listed.
    """
    if docs is None:
        docs = list(FreeCAD.listDocuments().values())
    repaired = []
    skipped = []
    touched = []
    for doc in docs:
        for link in doc.Objects:
            if "LinkedObject" not in link.PropertiesList or link.LinkedObject is not None:
                continue
            target = _broken_link_target(link)
            if target is None:
                continue
            wanted, label, file_name = target
            source = _find_open_document(doc, label, file_name)
            if source is None:
                continue
            boards = boards_in(source)
            if not boards or not _looks_like_board(wanted, source, boards):
                continue
            where = "{} in {}".format(link.Label, doc.Label)
            if len(boards) > 1:
                skipped.append((link, "{}: {} has {} boards, so pick the right one by hand".format(
                    where, source.Label, len(boards))))
                continue
            link.LinkedObject = boards[0]
            repaired.append((link, "{}: was '{}', now '{}' in {}".format(where, wanted, boards[0].Name, source.Label)))
            if doc not in touched:
                touched.append(doc)
    for doc in touched:
        doc.recompute()
    return repaired, skipped
