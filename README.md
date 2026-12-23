# godot-graph

Fast code lookup for C# Godot projects. It runs a pinned [graphify](https://github.com/Graphify-Labs/graphify)
for the C# code and adds what graphify skips: scenes, `.tres` resources, shaders, autoloads, signals set in
the editor, and links made by string id (`Behavior = "laser"` to `[WeaponBehavior("laser")]`).

Everything runs locally, with no LLM or API key.

## Install (Linux, macOS, Windows)

1. Install Git and Python 3.11.5 to 3.14.
2. From your game folder, clone this repo next to it: `git clone https://github.com/kirixsk/godot-graph ../godot-graph`
3. Run it from the game folder:

| Shell | Command |
| --- | --- |
| Linux, macOS, Git Bash | `../godot-graph/gg.sh refresh` |
| PowerShell, cmd | `..\godot-graph\gg.cmd refresh` |

The first run downloads graphify into `godot-graph/.deps`. Nothing is installed system-wide.

## Use

    gg.sh find "laser rifle"           names containing the text: ids, display names, files, symbols
    gg.sh explain laser_rifle          what it links to and what links to it
    gg.sh affected LaserBehavior       what depends on it
    gg.sh path soldier LaserBehavior   how two things connect
    gg.sh callers FindWeapon           call sites, also: def, callees, tests, outline FILE
    gg.sh check                        content ids and res:// paths that point nowhere

## Staying current

Each command compares file sizes and times with the last build and refreshes first if anything changed.
There is no hook or watcher to set up. Do not commit the graph (`.godot-graph/`): it is rebuilt on each machine.

## Add a project

1. Add `/.godot-graph/` to `.gitignore`.
2. Add a `.graphifyignore` with `addons/`, `*.import`, `*.uid` and `*.translation`.
3. If the project links content by string ids, add `.godot-graph.json`:

```json
{
  "exclude": ["addons"],
  "id_field": "Id",
  "name_field": "NameKey",
  "translations": "assets/i18n/strings.csv",
  "refs": {
    "WeaponResource.Behavior": ["attr:WeaponBehavior"],
    "FormResource.Weapons": ["def:WeaponResource"],
    "*.Icon": ["path:assets/sprites/{}.png"]
  },
  "allow": ["any"]
}
```

`refs` maps `Class.Field` to where its value points: `attr:` a class with that C# attribute, `def:` a resource
of that class, `path:` a file. `allow` lists values that are valid but point nowhere.

## Index more than the game folder

If `project.godot` is in a subfolder, you can index the whole repository, so test projects and tools
next to the game show up too. Put `.godot-graph.json` in the repository's top folder and name the game's folder:

```json
{ "project": "src" }
```

Lookups from anywhere in the repository then use that one graph. `res://` still means the game folder; everything
else (`exclude`, `translations`, `path:` rules and the paths in results) is relative to the top folder.
`.graphifyignore` and the `/.godot-graph/` line in `.gitignore` belong there too. Without `project`, nothing changes.

## Limits

- GDScript files are linked as files; their functions are not indexed.
- Links marked `INFERRED` come from a C# or Python string equal to a content id, so they can be coincidences.
- Calls graphify cannot resolve are missing. Use grep when you need every occurrence, such as for a rename.

## Tests

    python -m unittest discover tests

The graph format is graphify's own, so run the tests after changing the pinned version in `gg.py`.

## License

MIT, see [LICENSE](LICENSE). graphify is a separate project with its own license; it is downloaded, not included.
