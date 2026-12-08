---
name: openscad-design
description: Write OpenSCAD models whose parameters work in the Customizer - grouped into tabs, described, limited to sensible values with sliders, dropdowns and checkboxes, with internal values hidden. Use this whenever you write or edit a .scad file, or someone asks to make a model parametric, customizable or configurable, to organise or clean up its parameters, to add Customizer sliders or options, or to save parameter presets - even if they never say "Customizer".
compatibility: OpenSCAD 2019.05 or newer.
---

# OpenSCAD designs

This skill covers one thing so far: how to lay out a model's parameters, using the [Customizer syntax](https://en.wikibooks.org/wiki/OpenSCAD_User_Manual/Customizer). The syntax is all comments, so the file runs the same without the Customizer.

## Layout of a file

1. `include` and `use` lines.
2. Parameters, grouped into tabs.
3. `/* [Hidden] */`, then fixed and derived values.
4. Modules, functions and geometry.

The Customizer only reads assignments **before the first `{`** in the main file. Parameters declared after a module, or in an included file, never appear.

## Example

```openscad
/* [Box] */
// Inside length (mm)
inner_l = 80; // [20:1:200]
// Inside width (mm)
inner_w = 50; // [20:1:200]
// Wall thickness (mm)
wall = 2; // [0.8:0.4:4]

/* [Lid] */
// Add a matching lid
with_lid = true;
// Lid fit
lid_clearance = 0.2; // [0.1:Tight, 0.2:Normal, 0.4:Loose]
// Text on the lid, up to 12 characters
label = "PARTS"; // 12

/* [Screws] */
// Screw size
screw = "M3"; // [M2, M3, M4]
// Hole position from the inner corner, X and Y (mm)
screw_inset = [5, 5]; // [3:0.5:15]

/* [Hidden] */
$fn = 64;
outer_l = inner_l + 2 * wall;
outer_w = inner_w + 2 * wall;
screw_d = screw == "M2" ? 2.4 : screw == "M3" ? 3.4 : 4.5;

module box() {
    // ...
}
```

## Tabs

- `/* [Tab name] */` on its own line starts a tab. Everything below belongs to it until the next one.
- Group by the part or feature a person is thinking about (Box, Lid, Screws), not by data type.
- `/* [Global] */` parameters are shown on every tab.
- `/* [Hidden] */` parameters are never shown. The capital H matters.
- Parameters above the first tab comment land in a tab called "Parameters", so put every one under a named tab.

## Descriptions

Put one `//` line directly above each parameter, starting at the left margin. Say what it measures and the unit; for a size that could be read two ways, say which ("inside length", "including the base"). Keep the trailing comment for the allowed values only: text mixed into it breaks the widget.

## Allowed values

The trailing comment picks the widget:

| Widget | Syntax |
|---|---|
| Slider, min to max | `wall = 2; // [1:5]` |
| Slider with step (`[min:step:max]`) | `wall = 2; // [0.8:0.4:4]` |
| Slider, 0 to max | `count = 4; // [10]` |
| Dropdown, numbers | `sides = 6; // [4, 6, 8]` |
| Dropdown, strings | `style = "flat"; // [flat, round, chamfer]` |
| Dropdown with labels (`value:Label`) | `size = 10; // [10:Small, 20:Medium]` |
| Dropdown with labels, strings | `size = "S"; // [S:Small, L:Large]` |
| Checkbox | `with_lid = true;` |
| Spinbox with step | `gap = 1.5; // 0.5` |
| Text box with maximum length | `label = "PARTS"; // 12` |
| Vector, up to 4 numbers | `inset = [5, 5]; // [3:0.5:15]` |

- Give every number a range or a list. Without one the Customizer guesses, and treats `1.0` as an integer.
- Choose limits that still produce a valid part, and make the default one of the allowed values (on a step, or in the list).
- With labels, the part before the colon is the value the code gets.

## What can be a parameter

Only a literal: a number, string, boolean, or a list of up to four numbers. `half = width / 2;`, `str(...)` and longer or nested lists are not shown. Put derived values and long tables under `/* [Hidden] */` anyway, so they stay hidden if someone later turns one into a literal. Constants that are literals (`$fn`, `eps = 0.01;`) **must** go there, or they show up as settings.

## Presets

The Customizer saves named parameter sets in a JSON file beside the model (`box.json` for `box.scad`). All values are strings, and a set may list only some parameters:

```json
{
    "parameterSets": {
        "large": { "inner_l": "150", "inner_w": "90", "with_lid": "false" }
    },
    "fileFormatVersion": "1"
}
```

```bash
openscad -o box_large.stl -p box.json -P large box.scad
```

- A set overrides `-D` for the same parameter. To set one from the command line while using a preset, leave it out of the set.
- `/* [Hidden] */` values are not read back from a preset.
- Renaming a parameter silently breaks saved sets that use the old name, so say so when you rename one.

## Check

Run `openscad -o check.stl model.scad` and fix every warning. When editing someone's file, keep parameter names and default values unless asked to change them.
