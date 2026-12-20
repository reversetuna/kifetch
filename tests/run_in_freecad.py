"""End to end test. Run it inside the FreeCAD GUI with the addon installed:

    freecad tests/run_in_freecad.py

It needs kicad-cli. The result is written to the file named by the
KIFETCH_TEST_LOG environment variable (default: kifetch_test.log in
the temp folder), and FreeCAD exits with code 0 on success.
"""

import os
import shutil
import tempfile
import traceback

import FreeCAD
import FreeCADGui

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.environ.get("KIFETCH_TEST_LOG", os.path.join(tempfile.gettempdir(), "kifetch_test.log"))
SHOT = os.environ.get("KIFETCH_TEST_IMAGE", "")
lines = []
if os.path.exists(LOG):
    os.remove(LOG)


def log(text):
    lines.append(str(text))
    with open(LOG, "a") as handle:
        handle.write(str(text) + "\n")


def check(condition, text):
    log(("ok    " if condition else "FAIL  ") + text)
    if not condition:
        raise AssertionError(text)


def face_colors(obj):
    view = obj.ViewObject
    if hasattr(view, "ShapeAppearance"):
        return [tuple(round(c, 2) for c in m.DiffuseColor[:3]) for m in view.ShapeAppearance]
    return [tuple(round(c, 2) for c in color[:3]) for color in view.DiffuseColor]


def has_color(colors, rgb):
    return any(all(abs(a - b) < 0.03 for a, b in zip(color, rgb)) for color in colors)


def run():
    from kifetch import board, commands
    from PySide import QtWidgets

    def fail_instead_of_dialog(title, err):
        raise AssertionError("{}: {}".format(title, err))

    commands._show_error = fail_instead_of_dialog

    work = tempfile.mkdtemp(prefix="kifetch_test_")
    shutil.copytree(os.path.join(HERE, "sample"), os.path.join(work, "pcb"))
    pcb = os.path.join(work, "pcb", "sample.kicad_pcb")
    cli = board.find_cli()
    check(bool(cli), "kicad-cli found at {}".format(cli))

    # The commands and the toolbar exist.
    registered = FreeCADGui.listCommands()
    check("Kifetch_Import" in registered and "Kifetch_Reload" in registered, "commands are registered")
    bars = [bar.windowTitle() for bar in FreeCADGui.getMainWindow().findChildren(QtWidgets.QToolBar)]
    check("KiCad Reload" not in bars, "toolbar from the old addon name is gone")
    check("kifetch" in bars, "toolbar is present in the {} workbench".format(FreeCADGui.activeWorkbench().name()))

    # The options window builds, and greys out options this KiCad does not have.
    from kifetch import kicad_cli
    dialog = commands.ImportOptionsDialog(pcb, board.default_options(), kicad_cli.supported_flags(cli) - {"--include-zones"})
    chosen = dialog.options()
    check(chosen["Mode"] == board.MODE_MERGED and chosen["SubstituteModels"] is True, "options window has the expected defaults")
    check(not dialog.boxes["IncludeZones"].isEnabled(), "unsupported options are disabled")

    doc = FreeCAD.newDocument("Machine")
    options = {"Mode": board.MODE_MERGED, "IncludeTracks": True, "IncludePads": True}
    merged = board.import_board(doc, pcb, options, cli)
    name = merged.Name
    faces_before = len(merged.Shape.Faces)
    colors = face_colors(merged)
    check(merged.TypeId == "Part::Feature", "merged board is one Part::Feature")
    check(len(colors) == faces_before, "one color per face ({} faces)".format(faces_before))
    check(has_color(colors, (0.8, 0.1, 0.1)), "red component color came through")
    check(has_color(colors, (0.1, 0.2, 0.9)), "blue component color came through")
    check(len(set(colors)) >= 4, "board and copper have their own colors ({} distinct)".format(len(set(colors))))
    check(FreeCAD.ActiveDocument is doc, "active document is unchanged after import")
    check(len(FreeCAD.listDocuments()) == 1, "no temporary document is left open")
    box_before = merged.Shape.BoundBox
    check(abs(box_before.XLength - 30) < 0.5 and abs(box_before.YLength - 20) < 0.5, "board outline is 30 x 20 mm")

    # Move the board, and make another object depend on it.
    placement = FreeCAD.Placement(FreeCAD.Vector(50, 60, 70), FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), 30))
    merged.Placement = placement
    merged.Label = "Motherboard"
    link = doc.addObject("App::Link", "BoardLink")
    link.LinkedObject = merged
    doc.recompute()

    # Edit the board in "KiCad": wider outline, resistor moved.
    with open(pcb) as handle:
        text = handle.read()
    text = text.replace("(end 130 120)", "(end 145 120)").replace("(at 110 105)", "(at 112 115)")
    with open(pcb, "w") as handle:
        handle.write(text)

    FreeCADGui.Selection.clearSelection()
    FreeCADGui.Selection.addSelection(merged)
    FreeCADGui.runCommand("Kifetch_Reload")
    merged = doc.getObject(name)
    check(merged is not None and merged.Label == "Motherboard", "same object and label after reload")
    check(merged.Placement.isSame(placement, 1e-6), "placement is kept after reload")
    check(link.LinkedObject is merged, "an object that depends on the board still points at it")
    local = merged.Shape.copy()
    local.Placement = FreeCAD.Placement()
    check(abs(local.BoundBox.XLength - 45) < 0.5, "new outline (45 mm wide) was loaded")
    colors = face_colors(merged)
    check(len(colors) == len(merged.Shape.Faces) and has_color(colors, (0.8, 0.1, 0.1)), "colors are kept after reload")
    check(FreeCAD.ActiveDocument is doc and len(FreeCAD.listDocuments()) == 1, "documents are unchanged after reload")
    doc.undo()
    doc.recompute()
    local = doc.getObject(name).Shape.copy()
    local.Placement = FreeCAD.Placement()
    check(abs(local.BoundBox.XLength - 30) < 0.5, "undo brings the previous board back")
    doc.redo()
    doc.recompute()

    # The board is still found after the project moves to another folder.
    saved = os.path.join(work, "machine.FCStd")
    doc.saveAs(saved)
    board.reload_board(merged, cli)
    check(merged.BoardFileRelative == "pcb/sample.kicad_pcb", "relative path is stored ({})".format(merged.BoardFileRelative))
    merged.BoardFile = "/somewhere/else/sample.kicad_pcb"
    board.reload_board(merged, cli)
    check(os.path.samefile(merged.BoardFile, pcb), "relative path is used when the absolute path is gone")

    # Separate components.
    shutil.copytree(os.path.join(HERE, "sample"), os.path.join(work, "pcb2"))
    pcb2 = os.path.join(work, "pcb2", "sample.kicad_pcb")
    parts = board.import_board(doc, pcb2, {"Mode": board.MODE_COMPONENTS}, cli)
    parts_name = parts.Name
    check(parts.TypeId == "App::Part", "components board is an App::Part")
    solids = [doc.getObject(n) for n in parts.ImportedObjects]
    solids = [o for o in solids if o.isDerivedFrom("Part::Feature")]
    check(len(solids) == 3, "board body and two components are separate objects")
    child_colors = [face_colors(o)[0] for o in solids]
    check(has_color(child_colors, (0.8, 0.1, 0.1)) and has_color(child_colors, (0.1, 0.2, 0.9)), "component colors came through")
    count = len(doc.Objects)
    parts.Placement = placement
    FreeCADGui.Selection.clearSelection()
    FreeCADGui.Selection.addSelection(solids[0])
    FreeCADGui.runCommand("Kifetch_Reload")
    parts = doc.getObject(parts_name)
    check(parts is not None and parts.Placement.isSame(placement, 1e-6), "components board keeps its name and placement")
    check(len(doc.Objects) == count, "old components are replaced, not duplicated")
    check(all(doc.getObject(n) is not None for n in parts.ImportedObjects), "new components are inside the board")

    # Reload with nothing selected reloads every board.
    merged.LastReload = ""
    parts.LastReload = ""
    FreeCADGui.Selection.clearSelection()
    FreeCADGui.runCommand("Kifetch_Reload")
    check(bool(merged.LastReload) and bool(parts.LastReload), "reload with no selection reloads all boards")

    # A missing file gives a clear error and leaves the board alone.
    faces = len(merged.Shape.Faces)
    os.rename(pcb, pcb + ".gone")
    merged.BoardFile = pcb
    try:
        board.reload_board(merged, cli)
        check(False, "missing board file raises an error")
    except board.KifetchError as err:
        check("not found" in str(err), "missing board file raises a clear error")
    check(len(merged.Shape.Faces) == faces, "board is untouched after a failed reload")
    os.rename(pcb + ".gone", pcb)

    # The document opens again with the board intact.
    doc.save()
    FreeCAD.closeDocument(doc.Name)
    doc = FreeCAD.openDocument(saved)
    merged = doc.getObject(name)
    check(board.is_board(merged) and has_color(face_colors(merged), (0.1, 0.2, 0.9)), "saved document reopens with colors")
    board.reload_board(merged, cli)
    check(True, "reload works after reopening")

    if SHOT:
        parts = doc.getObject(parts_name)
        parts.ViewObject.Visibility = False
        merged.Placement = FreeCAD.Placement()
        doc.recompute()
        view = FreeCADGui.getDocument(doc.Name).activeView()
        view.viewIsometric()
        view.fitAll()
        view.saveImage(SHOT, 1200, 800, "White")
        log("image " + SHOT)
    shutil.rmtree(work, ignore_errors=True)


def close_all():
    for name in list(FreeCAD.listDocuments().keys()):
        FreeCAD.closeDocument(name)


def run_links():
    """Links from assemblies in other documents keep working."""
    import Part
    from kifetch import board, commands

    close_all()
    work = tempfile.mkdtemp(prefix="kifetch_test_links_")
    shutil.copytree(os.path.join(HERE, "sample"), os.path.join(work, "pcb"))
    pcb = os.path.join(work, "pcb", "sample.kicad_pcb")
    cli = board.find_cli()
    placement = FreeCAD.Placement(FreeCAD.Vector(5, 6, 7), FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), 45))

    def assembly_with_link(file_name, target, link_name="BoardLink"):
        doc = FreeCAD.newDocument(os.path.splitext(file_name)[0])
        doc.saveAs(os.path.join(work, file_name))
        assembly = doc.addObject("Assembly::AssemblyObject", "Assembly")
        link = assembly.newObject("App::Link", link_name)
        link.LinkedObject = target
        link.Placement = placement
        doc.recompute()
        doc.save()
        return doc, link

    # A board document that still holds an import from another tool: a
    # container with the board inside, linked from two assemblies.
    bdoc = FreeCAD.newDocument("ring")
    bdoc.saveAs(os.path.join(work, "ring.FCStd"))
    old = bdoc.addObject("App::Part", "Board_5df5")
    inner = bdoc.addObject("App::Part", "Board_Geoms_5df5")
    solid = bdoc.addObject("Part::Feature", "Pcb_5df5")
    solid.Shape = Part.makeBox(30, 20, 1.6)
    inner.addObject(solid)
    old.addObject(inner)
    holder = bdoc.addObject("App::DocumentObjectGroup", "Holder")
    holder.addObject(old)
    bdoc.recompute()
    bdoc.save()
    open_doc, open_link = assembly_with_link("open_assembly.FCStd", old)
    closed_doc, _link = assembly_with_link("closed_assembly.FCStd", old)
    closed_file = closed_doc.FileName
    FreeCAD.closeDocument(closed_doc.Name)

    # Import with the old object selected: the board takes over from it.
    FreeCAD.setActiveDocument(bdoc.Name)
    new = board.import_board(bdoc, pcb, {"Mode": board.MODE_MERGED}, cli, replace=old)
    check(new.Name == "Board_5df5" and board.is_board(new), "the new board takes the old object's name")
    check(bdoc.getObject("Pcb_5df5") is None and bdoc.getObject("Board_Geoms_5df5") is None, "the old import is removed")
    check(sorted(o.Name for o in bdoc.Objects) == ["Board_5df5", "Holder"], "nothing is left behind from the old import")
    check(new in holder.Group, "the new board sits in the same group as the old one")
    check(open_link.LinkedObject is new and open_link.isValid(), "a link from an open assembly points at the new board")
    check(open_link.Placement.isSame(placement, 1e-6), "that link keeps its placement")
    bdoc.save()
    open_doc.save()
    closed_doc = FreeCAD.openDocument(closed_file)
    closed_link = closed_doc.getObject("BoardLink")
    check(closed_link.LinkedObject is new and closed_link.isValid(), "a link from an assembly that was closed still works")

    # Importing the same file again reloads the board. It does not add a copy.
    count = len(bdoc.Objects)
    again = board.import_board(bdoc, pcb, {"Mode": board.MODE_MERGED, "IncludeTracks": True}, cli)
    check(again is new and len(bdoc.Objects) == count, "importing the same board again reloads it in place")
    check(new.IncludeTracks is True, "the second import applies its options")
    swapped = board.import_board(bdoc, pcb, {"Mode": board.MODE_COMPONENTS}, cli)
    check(swapped.Name == "Board_5df5" and swapped.TypeId == "App::Part", "changing to separate components keeps the name")
    check(open_link.LinkedObject is swapped and closed_link.LinkedObject is swapped, "links follow the change of mode")
    new = board.import_board(bdoc, pcb, {"Mode": board.MODE_MERGED}, cli)
    check(new.Name == "Board_5df5" and open_link.LinkedObject is new, "changing back keeps the name and the links")

    # Reload from inside the assembly, with the linked board selected.
    with open(pcb) as handle:
        text = handle.read()
    with open(pcb, "w") as handle:
        handle.write(text.replace("(end 130 120)", "(end 150 120)"))
    FreeCAD.setActiveDocument(open_doc.Name)
    FreeCADGui.setActiveDocument(open_doc.Name)
    FreeCADGui.Selection.clearSelection()
    FreeCADGui.Selection.addSelection(open_link)
    FreeCADGui.runCommand("Kifetch_Reload")
    open_doc.recompute()
    local = new.Shape.copy()
    local.Placement = FreeCAD.Placement()
    check(abs(local.BoundBox.XLength - 50) < 0.5, "reload works from a board selected in an assembly")
    check(open_link.LinkedObject is new and open_link.isValid(), "the assembly link is intact after that reload")
    check(FreeCAD.ActiveDocument is open_doc, "the assembly is still the active document")

    # Reload from a top level assembly with nothing selected: every board it
    # links to is reloaded, also through a sub assembly in another document.
    top_doc, _top_link = assembly_with_link("top_assembly.FCStd", open_doc.getObject("Assembly"), "SubAssembly")
    check(board.linked_boards(top_doc) == [new], "a top level assembly finds the board through a sub assembly")
    with open(pcb, "w") as handle:
        handle.write(text.replace("(end 130 120)", "(end 155 120)"))
    FreeCAD.setActiveDocument(top_doc.Name)
    FreeCADGui.setActiveDocument(top_doc.Name)
    FreeCADGui.Selection.clearSelection()
    FreeCADGui.runCommand("Kifetch_Reload")
    local = new.Shape.copy()
    local.Placement = FreeCAD.Placement()
    check(abs(local.BoundBox.XLength - 55) < 0.5, "reload with nothing selected in a top level assembly reloads linked boards")
    check(open_link.LinkedObject is new and open_link.isValid(), "links are intact after that reload")
    top_doc.save()
    FreeCAD.closeDocument(top_doc.Name)

    # A link that is already broken: the board was deleted and imported again
    # under a new name while the assembly was closed.
    for doc in (bdoc, open_doc, closed_doc):
        doc.save()
    FreeCAD.closeDocument(open_doc.Name)
    FreeCAD.closeDocument(closed_doc.Name)
    bdoc.removeObject(new.Name)
    bdoc.addObject("Part::Feature", "Placeholder")  # takes the name "Board"'s place in line
    fresh = board.import_board(bdoc, pcb, {"Mode": board.MODE_MERGED}, cli)
    bdoc.removeObject("Placeholder")
    check(fresh.Name != "Board_5df5", "set up a board with a different name ({})".format(fresh.Name))
    bdoc.save()
    open_doc = FreeCAD.openDocument(os.path.join(work, "open_assembly.FCStd"))
    open_link = open_doc.getObject("BoardLink")
    check(open_link.LinkedObject is None, "the link is broken before the reload")
    stamp = fresh.LastReload
    fresh.LastReload = ""
    FreeCAD.setActiveDocument(open_doc.Name)
    FreeCADGui.setActiveDocument(open_doc.Name)
    FreeCADGui.Selection.clearSelection()
    FreeCADGui.runCommand("Kifetch_Reload")
    check(open_link.LinkedObject is fresh and open_link.isValid(), "the reload button repairs the broken link")
    check(bool(fresh.LastReload) and bool(stamp), "the same click reloads the board behind the repaired link")
    check(open_link.Placement.isSame(placement, 1e-6), "the repaired link keeps its placement")
    repaired, skipped = board.repair_links()
    check(not repaired and not skipped, "a second repair finds nothing to do")

    group = FreeCAD.ParamGet(commands.TOOLBAR_PARAM + "/" + commands.TOOLBAR_GROUP)
    check(all(group.GetString(c, "") for c in commands.COMMANDS), "the toolbar has both buttons")
    check(not group.GetString("Kifetch_RepairLinks", "") and "Kifetch_RepairLinks" not in FreeCADGui.listCommands(), "the separate repair button is gone")
    close_all()
    shutil.rmtree(work, ignore_errors=True)


code = 0
try:
    run()
    run_links()
    log("PASSED")
except Exception:
    log(traceback.format_exc())
    log("FAILED")
    code = 1
os._exit(code)
