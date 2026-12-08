---
name: openscad-drawing
description: Make clean dimensioned engineering drawings (SVG, true-size PDF, PNG) from OpenSCAD models, with orthographic views, automatic hidden lines, hatched sections, dimensions, hole callouts, a title block, and a parameter drawing showing which .scad variable controls which dimension. Use this whenever someone wants a technical, shop, fabrication or dimensioned drawing of a .scad model or of a part they describe, wants to document or annotate an OpenSCAD part, asks for views or a section of it, or wants to see or adjust how a model's variables affect its shape - even if they only say "drawing" or "PNG of the part".
compatibility: python3, OpenSCAD 2021.01 or newer; rsvg-convert for PDF and PNG output.
---

# Drawings from OpenSCAD models

`scripts/scaddraw.py` does the geometry: OpenSCAD meshes the model, and the script projects it, finds visible and hidden edges, hatches sections, lays out the sheet and draws. You decide what to show and what to dimension. No OpenSCAD drawing library is needed.

## Ask before guessing a size

Before modelling, check whether any size or position in the request can be read two ways **and** the readings give different parts. Typical cases:

- a height or length that may or may not include a base, flange or floor ("5 mm base, upright 30 mm tall"; "15 thick flange, boss 180 long")
- "10 mm in from the corner": to each edge, or along the diagonal
- a wall or clearance that may be inside or outside the stated size
- radius or diameter not stated for a round feature

If so, ask first, in one message that covers every such point. Give the readings with the resulting numbers ("30 overall, so 25 above the base, or 30 above the base, so 35 overall?"), and wait for the answer. A finished drawing looks authoritative, and an assumption mentioned in the reply is easy to miss; the wrong part then gets made.

Do not ask about things that only affect presentation (sheet, scale, views, projection): choose and say which. Do not ask when the file or the wording already settles it. Missing material, finish or tolerances are not ambiguities: leave them blank (see "Do not invent").

If nobody can answer (a scripted or unattended run, or you were told not to ask), pick the most likely reading, and put it in the sheet's `notes` as well as in your reply, so it travels with the drawing.

## Workflow

1. Write the model as a `.scad` file (or use the user's), in millimetres, with named variables. Use `$fn` of at least 64: facets that turn more than 20 degrees are drawn as edges.
2. Copy `scripts/scaddraw.py` beside it and write a short `drawing.py` (below), so the user can regenerate the sheet. Take every size from `part.params`, never retype a number: then changing the `.scad` updates the drawing.
3. Save both sheets (the shop drawing and the parameter drawing) and run `python3 drawing.py`. Fix every `LAYOUT:` line it prints.
4. Open the PNG and look. The check cannot tell whether a dimension is missing, duplicated or confusing. Could someone make the part from this sheet alone?

## Example

```python
from scaddraw import Model, View, Sheet

part = Model("plate.scad")                  # or Model("lib.scad", call="plate();")
p = part.params                             # the file's top-level variables, evaluated
L, W, T = p["plate_l"], p["plate_w"], p["plate_t"]
d, i = p["hole_d"], p["hole_inset"]

front = View(part, "front")
top = View(part, "top")
right = View(part, "right")

top.dim_h((0, 0), (L, 0), side="top", var="plate_l")   # points are model coordinates in the view's plane
top.dim_v((0, 0), (0, W), var="plate_w")
top.dim_h((0, 0), (i, i), var="hole_inset")            # hole position
top.dim_v((0, 0), (i, i), side="right", var="hole_inset")
top.diameter((i, i), d, note="THRU", var="hole_d")
front.dim_v((0, 0), (0, T), var="plate_t")
front.centerline((i, -3), (i, T + 3))

sheet = Sheet("A4", title="Plate", notes=["All dimensions in mm."])
sheet.arrange(front, top=top, side=right)
sheet.save("plate_drawing")                 # .svg, .pdf, .png
sheet.save("plate_params", params=True)     # same views, labelled with variable names
```

## Parameter drawings

The user wants to see how the variables in the `.scad` file relate to the model, so they can decide what to adjust. Always produce this sheet alongside the shop drawing.

- **Model for it.** Lay the file out as the Customizer expects (see the `openscad-design` skill): every size a person might change is a literal variable with a `//` description on the line above, under a `/* [Tab] */`; constants and derived values (`pitch_x = plate_l - 2*hole_inset;`) go under `/* [Hidden] */`.
- **Only inputs are shown.** An input is a literal value (number, string, boolean, up to four numbers) assigned before the first `{` and not under `[Hidden]`. Hidden and computed variables (`width = 2*height;`) appear neither in the table nor as dimensions. The description becomes the "meaning" column.
- **Say what each dimension is.** Pass `var=` to `dim_h`, `dim_v`, `diameter` or `radius`: a variable name, or simple arithmetic to label the shop drawing's size check. The script raises if it does not equal the measured size. Never silence that by dropping `var=`; fix the points or the expression. The parameter sheet keeps only annotations whose `var=` is a single input (`"plate_l"`, `"inset[0]"`); everything else is left off it.
- **Cover the parameters.** `save(..., params=True)` lists inputs that appear on no dimension. Add a dimension that measures each geometric one directly, even if the shop drawing would not need it. Counts, angles and settings may stay table-only; tell the user which.
- The parameter sheet moves to larger paper if the names do not fit. It is for understanding the model, not for manufacture.
- **Trying values:** `python3 drawing.py -D plate_l=180 -D hole_inset=15` redraws with new values without editing the `.scad` (it overwrites the PNGs; run without `-D` to restore). Mention this to the user. It works only for top-level variables of the file given to `Model`, not of files it includes.

## API

**Views**: `View(model, name, cut=None, hidden=None, label=None)`, name one of front (from -Y), back, right (from +X), left, top, bottom. A view's points are the two model coordinates you see: `(x, z)` front and back, `(y, z)` right and left, `(x, y)` top and bottom. Values are model values, never paper positions; scaling is automatic.

**Sections**: `cut=` is the model coordinate of the cutting plane along the viewing direction (`View(part, "front", cut=25)` cuts at y=25). The near side is removed, the cut face hatched and hidden lines left off. Give it `label="SECTION A-A"` and mark the plane on another view with `cutting_plane(at, "A", vertical=...)`, where `at` is the coordinate in that view.

**Annotations** (methods of a view):

| Method | Use |
|---|---|
| `dim_h(a, b, side="bottom"/"top", level=None, text, prefix, suffix, ref)` | horizontal distance |
| `dim_v(a, b, side="left"/"right", ...)` | vertical distance |
| `diameter(center, d, angle=None, count, note, text, length=None)` | circle seen face on, with centre mark |
| `radius(center, r, angle=None, text, length=None)` | arc or fillet |
| `center_mark(center, d)`, `centerline(a, b)` | other holes and axes |

Dimensions sit outside the view and stack by themselves, smallest nearest. Labels are the true distance. `prefix="Ø"` for a diameter seen side on, `ref=True` for brackets. Leave a callout's `angle` and `length` out and it is placed clear of corners, dimensions and other views; set them (degrees from +X, paper mm) only to override.

**Sheet**: `Sheet(size, scale="auto", projection="third"/"first", title, material, finish, drawing_no, drawn_by, date, notes)`. Sizes A4 to A1, ANSI_A, ANSI_B, landscape. `arrange(front, top=None, side=None, extra=())` places the views by the projection convention and picks the scale. `side` is a right or left view. `extra` holds sections that go in the row beside the front view.

## Choosing views

- Show what is needed and no more: a flat plate needs a top view and one edge view.
- Orient the model so the front view shows the most characteristic shape.
- A turned part reads best with its axis horizontal: `Model("p.scad", call="rotate([0,90,0]) bushing();")`, then a section in front view and an end view as `side`. This also keeps the projection correct and uses a landscape sheet well.
- An end view placed through `extra` is not in a projected position; use `top` or `side` for it.
- Centre lines and centre marks are not automatic. Add them to every view that shows a hole or axis.

## Do not invent

People manufacture from these sheets. Leave material, finish, tolerances, thread or fit classes, names and edge treatment off the drawing unless the user gave them, and list what is missing in your reply. A size you would have to assume is a question to ask first (see "Ask before guessing a size").

## Limits

Say so when they matter: no auxiliary or detail views, half or offset sections, thread representation, or tolerance and GD&T symbols (type tolerances with `text=`). The PDF is true to the stated scale only when printed at 100%.
