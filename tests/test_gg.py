"""End-to-end tests on a tiny project. Run: python -m unittest discover tests"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GG = Path(__file__).resolve().parent.parent / "gg.py"
FILES = {
    "project.godot": '[application]\nrun/main_scene="uid://main1"\n\n[autoload]\n\nGame="*res://src/Game.cs"\n',
    ".godot-graph.json": json.dumps({
        "id_field": "Id", "name_field": "NameKey", "translations": "strings.csv",
        "refs": {"GunResource.Behavior": ["attr:Behavior"], "GunResource.Next": ["def:GunResource"]}}),
    "strings.csv": "keys,en\nGUN_A,Größe Gun\n",
    "src/Game.cs": 'namespace N;\npublic partial class Game\n{\n    public void Load()\n    {\n'
                   '        X.Load("res://a.gdshader");\n        Find("gun_a");\n    }\n    public void OnHit() { }\n}\n',
    "src/GunResource.cs": "namespace N;\npublic partial class GunResource { public string Id; }\n",
    "src/Beam.cs": 'namespace N;\n[Behavior("beam")]\npublic sealed partial class Beam\n{\n    public void Tick() { }\n}\n',
    "src/Beam.Aim.cs": "namespace N;\npublic sealed partial class Beam\n{\n    public void Aim() { }\n}\n",
    "a.gdshader": "shader_type canvas_item;\nuniform float glow = 1.0;\n",
    "main.tscn": '[gd_scene load_steps=2 format=3 uid="uid://main1"]\n\n'
                 '[ext_resource type="Script" path="res://src/Game.cs" id="1"]\n\n'
                 '[node name="Main" type="Node"]\nscript = ExtResource("1")\n\n[node name="Btn" type="Button" parent="."]\n\n'
                 '[connection signal="pressed" from="Btn" to="." method="OnHit"]\n',
}


def gun(rid, behavior="beam", nxt=""):
    return ('[gd_resource type="Resource" script_class="GunResource" format=3]\n\n'
            '[ext_resource type="Script" path="res://src/GunResource.cs" id="1"]\n\n[resource]\n'
            f'script = ExtResource("1")\nId = "{rid}"\nNameKey = "GUN_A"\nBehavior = "{behavior}"\nNext = "{nxt}"\n')


class ProjectTest(unittest.TestCase):
    newline = "\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="gg tést ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, text in {**FILES, "guns/a.tres": gun("gun_a", nxt="gun_b"), "guns/b.tres": gun("gun_b")}.items():
            self.write(name, text)
        self.gg("refresh")

    def write(self, name, text):
        p = self.root / name
        p.parent.mkdir(exist_ok=True)
        p.write_text(text, "utf-8", newline=self.newline)

    def gg(self, *args):
        r = subprocess.run([sys.executable, str(GG), "--root", str(self.root), *args],
                           capture_output=True, encoding="utf-8")
        self.err, self.code = r.stderr, r.returncode
        return r.stdout

    def links(self):
        g = json.loads((self.root / ".godot-graph/graph.json").read_text("utf-8"))
        name = {n["id"]: n["label"].split(" (")[0] for n in g["nodes"]}
        return {(name[e["source"]], name[e["target"]]): e for e in g["links"] if e.get("_origin") == "godot"}

    def test_links(self):
        links = self.links()
        for pair in [("gun_a", "Beam"), ("gun_a", "gun_b"), ("gun_a", "GunResource"), ("a.gdshader", "glow"),
                     ("project.godot", "Game"), ("project.godot", "main.tscn"), ("Main", "Game"),
                     ("Btn", "Game.OnHit()"), ("Game.Load()", "a.gdshader"), ("Game.Load()", "gun_a")]:
            self.assertIn(pair, links)
        self.assertEqual(links[("Game.Load()", "gun_a")]["confidence"], "INFERRED")
        self.assertEqual(links[("gun_a", "gun_b")]["source_location"], "L10")

    def test_lookups(self):
        self.assertIn("guns/a.tres:1", self.gg("find", "größe", "gun_a"))
        self.assertIn("gun_a", self.gg("affected", "Beam"))
        self.gg("find", "nothing_here")
        self.assertEqual(self.code, 4)

    def test_every_kind_of_edit_shows_up_in_the_next_lookup(self):
        self.gg("find", "gun_a")
        self.assertNotIn("refreshed", self.err)
        self.write("guns/c.tres", gun("gun_c"))
        self.assertIn("guns/c.tres", self.gg("find", "gun_c"))
        (self.root / "guns/c.tres").unlink()
        self.assertNotIn("guns/c.tres", self.gg("find", "gun_c"))
        self.write("src/Extra.cs", "namespace N;\npublic class Extra { public void Go() { } }\n")
        self.assertIn("src/Extra.cs", self.gg("find", "Extra.Go"))
        self.assertIn(("gun_a", "Beam"), self.links())
        (self.root / "src/Extra.cs").unlink()
        self.assertNotIn("src/Extra.cs", self.gg("find", "Extra.Go"))

    def test_moved_file_keeps_calls_from_unchanged_files(self):
        self.write("src/Caller.cs", "namespace N;\npublic class Caller { public void Run() { Util.Help(); } }\n")
        self.write("src/Util.cs", "namespace N;\npublic static class Util { public static void Help() { } }\n")
        self.assertIn("Caller.Run()", self.gg("callers", "Util.Help"))
        (self.root / "lib").mkdir()
        (self.root / "src/Util.cs").rename(self.root / "lib/Util.cs")
        self.assertIn("Caller.Run()", self.gg("callers", "Util.Help"))

    def test_class_named_like_its_file_is_not_ambiguous(self):
        self.write("src/Plain.cs", "using Godot;\npublic partial class Plain : Node\n{\n    public Game G;\n}\n")
        for name in ("Plain", "Game"):
            self.assertIn(f"Node: {name}\n", self.gg("explain", name))
            self.assertEqual(self.code, 0)
        self.assertIn("Shortest path", self.gg("path", "project.godot", "Game"))

    def test_id_shared_by_two_resources_answers_for_both(self):
        self.write("alt/a.tres", gun("gun_a"))
        out = self.gg("explain", "gun_a")
        self.assertIn("guns/a.tres", out)
        self.assertIn("alt/a.tres", out)

    def test_check_reports_dangling_ids(self):
        self.gg("check")
        self.assertEqual(self.code, 0)
        self.write("guns/b.tres", gun("gun_b", behavior="baem"))
        self.assertIn('guns/b.tres:9: Behavior = "baem"', self.gg("check"))
        self.assertEqual(self.code, 1)


class FolderTargetTest(unittest.TestCase):
    """The game in a subfolder, with a C# test project and a Python tool next to it."""
    write, links = ProjectTest.write, ProjectTest.links
    newline = "\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="gg tést ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "game").mkdir()
        rules = json.loads(FILES[".godot-graph.json"])
        for name, text in {**FILES, "guns/a.tres": gun("gun_a", nxt="gun_b"), "guns/b.tres": gun("gun_b"),
                           "addons/x/x.tres": gun("addon_gun", behavior="none")}.items():
            if name != ".godot-graph.json":
                (self.root / "game" / name).parent.mkdir(parents=True, exist_ok=True)
                self.write(f"game/{name}", text)
        self.write(".godot-graph.json", json.dumps({**rules, "project": "game", "translations": "game/strings.csv"}))
        self.write("checks/GameTest.cs", "using N;\npublic class GameTest { public void Run(Game g) { g.Load(); } }\n")
        self.write("tools/make.py", 'GUNS = ["gun_a"]\n')

    def gg(self, *args, root=""):
        r = subprocess.run([sys.executable, str(GG), "--root", str(self.root / root), *args],
                           capture_output=True, encoding="utf-8")
        self.err, self.code = r.stderr, r.returncode
        return r.stdout

    def test_links_cross_the_project_folder(self):
        self.assertIn("all content ids", self.gg("check"))
        links = self.links()
        for pair in [("gun_a", "Beam"), ("gun_a", "gun_b"), ("project.godot", "Game"), ("project.godot", "main.tscn"),
                     ("Main", "Game"), ("Game.Load()", "a.gdshader"), ("make.py", "gun_a")]:
            self.assertIn(pair, links)
        self.assertIn("checks/GameTest.cs", self.gg("callers", "Game.Load"))
        self.assertIn("game/guns/a.tres:1", self.gg("find", "größe", "gun_a"))

    def test_every_folder_uses_the_same_graph(self):
        self.gg("refresh")
        for folder in ("game", "game/src", "checks"):
            self.assertIn("game/src/Beam.cs", self.gg("find", "Beam.Tick", root=folder))
            self.assertNotIn("refreshed", self.err)
        self.assertFalse((self.root / "game/.godot-graph").exists())

    def test_another_game_below_keeps_its_own_graph(self):
        self.write("other/project.godot", "[application]\n")
        self.write("other/Solo.cs", "public class Solo { }\n")
        self.assertIn("Solo.cs:1", self.gg("find", "Solo", root="other"))
        self.assertTrue((self.root / "other/.godot-graph/graph.json").exists())

    def test_wrong_project_folder_is_explained(self):
        self.write(".godot-graph.json", '{"project": "gaem"}')
        self.gg("find", "Beam")
        self.assertEqual(self.code, 1)
        self.assertIn('"gaem"', self.err)


class WindowsLineEndingsTest(ProjectTest):
    newline = "\r\n"


if __name__ == "__main__":
    unittest.main()
