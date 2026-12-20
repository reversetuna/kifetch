# kifetch

A FreeCAD addon that imports a KiCad board with its colors, and reloads it from the `.kicad_pcb` file with one click.

The board object remembers which file it came from. When the board changes in KiCad, click Reload KiCad Board. The object keeps its name, its label, and its placement, so there is nothing to delete, import again, or move back into position.

## Requirements

- FreeCAD 1.0 or newer
- KiCad 7 or newer. The addon uses `kicad-cli`, which is installed with KiCad.

Tested with FreeCAD 26.3 and KiCad 10.0.9.

## Install

In FreeCAD, open Edit > Preferences > Addon Manager, and add a custom repository:

- Repository URL: `https://github.com/reversetuna/kifetch`
- Branch: `main`

Then open Tools > Addon Manager, install kifetch, and restart FreeCAD.

To install by hand instead, clone this repository into the `Mod` folder inside the FreeCAD user data folder, and restart FreeCAD. The Python console in FreeCAD prints the user data folder when you run `FreeCAD.getUserAppDataDir()`.

## Use

The addon adds a kifetch toolbar with two buttons. The toolbar is shown in every workbench.

**Import KiCad Board** asks for a `.kicad_pcb` file, then shows the import options. The options are remembered for the next import.

- If the document already has this board, the board is reloaded. Importing the same file twice never adds a second copy.
- To take over from an older import, for example one made with another tool, select the old object first and leave "Replace the selected object" ticked. The new board gets the old object's name, placement, and place in the tree, and the old object is deleted. Because the name stays the same, links from assemblies keep working, including assemblies in documents that are closed.

**Reload KiCad Board** exports the board from KiCad again and updates the object in place.

- With one or more boards selected, only those boards are reloaded. A board selected inside an assembly is reloaded in its own document.
- With nothing selected, every board in the document is reloaded.
- In an assembly that has no boards of its own, every board it links to is reloaded, including boards inside sub assemblies in other documents. Save those documents afterwards.
- Save the board in KiCad first. The reload reads the file on disk.
- A reload is one undo step.

Reload also repairs broken links to boards. A link breaks when the object it pointed at was deleted and the board was imported again under a new name. On every click, each broken link in the open documents whose document now holds exactly one board is pointed at that board. The link keeps its placement. The status bar says how many links were repaired and which documents to save.

## Links From Assemblies

A link in FreeCAD points at an object by its name inside a document. Reloading keeps the name, so links survive a reload. Deleting a board and importing it again gives the new object a different name, such as `Board001`, and every link to the old name breaks.

So, to update a board, use Reload KiCad Board. To switch a board over from another import tool, use Import KiCad Board with the old object selected. Do not delete and import again.

## Import Options

| Option | What it does |
|---|---|
| Keep each component as a separate object | Off: the board is one object. On: the board is a container with one object per component |
| Substitute STEP models for VRML models | Uses the STEP model with the same name when a footprint only lists a VRML model |
| Board only, no components | Leaves out component models |
| Skip components marked Do Not Populate | |
| Skip components with an unspecified footprint type | |
| Include tracks and vias, pads, copper zones, inner copper layers | Adds copper to the model, in copper color |
| Include silkscreen, soldermask | Adds these layers in their board colors |
| Origin | Board default, grid origin, or drill origin |

Options that the installed KiCad version does not have are greyed out. Older KiCad versions have fewer of them.

Copper, silkscreen, and soldermask make the export slower and the model heavier, so they are off by default.

After import, the same options are properties of the board object, in the KiCad Board group. Change one, then click Reload KiCad Board.

## One Object Or Separate Components

**One object** is the default. The whole board is a single object with a color per face. This is the most stable choice: anything that refers to the board keeps referring to the same object after a reload.

**Separate components** gives one object per component, inside a container. Components can be hidden or selected on their own. On reload the container stays the same, and the objects inside it are replaced with new ones.

In both modes, a reference to one specific face or edge of the board can end up on a different face after a reload, because FreeCAD numbers the faces again when the geometry changes.

## Moving A Project

The board object stores the path to the `.kicad_pcb` file two ways: the full path, and the path relative to the FreeCAD document. If the full path does not exist, for example on another computer, the relative path is used. Keeping the FreeCAD file and the KiCad project in the same repository is enough for this to work.

To point a board at a different file, change its Board File property and reload.

## kicad-cli Location

The addon looks for `kicad-cli` on the system path and in the standard KiCad install locations on macOS, Windows, and Linux. If it is not found, the addon asks for its location once and remembers it.

## Tests

`tests/run_in_freecad.py` imports the sample board, edits it, reloads it, and checks the result. Run it with the addon installed:

```
freecad tests/run_in_freecad.py
```

## License

MIT
