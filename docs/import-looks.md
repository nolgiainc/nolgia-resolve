# Importing your own looks (NOL-2862)

What the Grade window uses to pick files, and what was measured in DaVinci
Resolve.

## The file dialogs

The plugin's window is made with Fusion's UIManager, which has no file
dialog of its own. The plugin asks Resolve for its file dialog through the
`fusion` object the script runs with:

- **Import a look:** `fusion.RequestFile("", "", {"FReqB_Multi": True,
  "FReqS_Title": ...})`. Blackmagic's Workflow Integrations example
  (`WorkflowIntegrationPythonExample.py`, in Resolve's Developer folder)
  calls this, with and without `FReqB_Multi`. That folder's README lists
  plugins for Windows and Mac OS X.
- **Import a folder:** `fusion.RequestDir("", {"FReqS_Title": ...})`. It is
  not in that example, so it was measured here.
- **The path box** under the buttons takes a pasted file or folder path. It
  works when a dialog does not open. If Resolve has no dialog, the window
  says so and points to the box.

No file type filter is passed. A filter's format for these calls is not
documented, and a wrong one could hide the files. NOLGIA refuses a file that
is not a `.cube` by name instead.

The Workflow Integrations example reads the answer to `FReqB_Multi` as a
table: `Path`, the folder, and the file names under `1`, `2`, and so on.
`gradewin.picked_paths` reads that table, joining each name to the folder. It
also reads one path, a list, or nothing (Cancel).

Measured in DaVinci Resolve Studio 21.1.1 (build 10) on Windows 11, with its
window, on December 18, 2026 (`tests/import_looks_resolve.py`, run twice; the
second run passed 16 of 17 checks):

- `RequestFile` with `FReqB_Multi` opened the Windows file dialog (window
  class `#32770`) with NOLGIA's title and the filter "All Files". The kit
  typed the folder, then two quoted file names. The dialog gave both paths in
  4.7 s, as a table (a Python `dict`), and NOLGIA listed both.
- `RequestDir` opened the Windows folder picker with NOLGIA's title. A typed
  path and Select Folder went into the folder. Select Folder again, with the
  box empty, picked it. NOLGIA added the folder, listed its good LUT and
  refused the other by name.
- Cancel in the folder picker gave nothing. The window said "Nothing was
  imported: no folder was picked."
- On macOS, neither dialog was run. The Workflow Integrations README lists
  Windows and Mac OS X for plugins, and its example uses `RequestFile`.
  Whether `RequestDir` opens a dialog on macOS is not known. The path box
  works there either way.

## The pictures and the Strength dial

An imported look gets its picture the way Resolve's own LUTs do: the frame
goes through the grade's CST IN, the LUT (`thumbs.cube_source`, the person's
Made for choice as its input) and the grade's CST OUT. In the same runs, two
made-up looks were imported: a Rec.709 look (33 points) and an S-Log3 to
Rec.709 LUT (33 points). An S-Log3 test chart was put on a timeline in a
throwaway project. Each picture was then compared with Resolve's still of the
clip graded with that LUT by the grade, in 8-bit levels. The numbers were the
same in both runs:

| Look | Strength | Picture | Mean, all pixels | Away from edges: mean, max |
|---|---|---|---|---|
| S-Log3 to Rec.709 | 100% | row, 160 x 90 | 0.30 | 0.09, 2 |
| Rec.709 warm look | 100% | row, 160 x 90 | 0.41 | 0.09, 1 |
| S-Log3 to Rec.709 | 50% | preview, 448 x 252 | 0.25 | 0.15, 3 |

At 50%, 99.78% of the values away from edges were within 2 levels and 99%
within 1. Every value 3 levels off was in one chart patch, the saturated
yellow, in its blue channel: 40 in the preview where Resolve's still has 37.
The made-up LUT clips blue to 0 there and lifts it with a power of 1/2.4,
the steepest part of its curve. This was not traced further. Resolve's 3D
LUT interpolation setting (trilinear or tetrahedral) did not come back from
`GetSetting`, so which one Resolve used is not known. NOLGIA's pictures use
trilinear.

The grade put each look on the LOOK node as its strength DCTL (`NOLGIA
Grade/LUTs at strength/Your LUTs/<name>/<name> 50%.dctl`), and the run
removed those files after.

Made for and Remove, in the same runs:

- Made for set to Cineon for the warm look. Resolve's own CurrentIndexChanged
  reached the window. The choice was kept, the row said "your choice", and
  the grade read the LUT as Cineon.
- An agent's `grade` `looks` listed the three imported looks with their
  input, `input_found_by` ("its title", the person's choice, an assumption)
  and `imported` (`file` or `folder`).
- Remove from the list took the warm look off the list, and the file was
  still there.
