<!-- adapters/godot_ai_adapter/brief.md
Purpose: What Godot AI's host is told before the task: a live Godot editor is open on this
  folder with Godot AI connected, what is offline here, and where the scene and the
  screenshot go. {outputs} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Godot AI runs here

You are driving a real **Godot 4.7** editor through **Godot AI**
(https://github.com/hi-godot/godot-ai), unmodified. The editor is already open on this folder
(the Godot project) with Godot AI's plugin at `addons/godot_ai`, copied from its release and
enabled; its MCP server is `godot`. Build what the task at the end asks for.

## Its tools here

- `editor_state`, `scene_get_hierarchy`, `node_get_properties`, `node_find`: what is open
  and what is in it. Start with `editor_state`.
- `scene_manage` (`create`, `save_as`), `scene_open`, `scene_save`: scenes.
- `node_create`, `node_set_property`, `node_manage`, `batch_execute`: nodes and their
  properties (`batch_execute` takes the plugin's own command names).
- `script_create`, `script_patch`, `script_attach`: GDScript. Every script and file you write
  is checked by Haskap before Godot sees it; read each write's `diagnostics`.
- `material_manage`, `camera_manage`, `csg_manage`, `ui_manage`, `theme_manage`,
  `resource_manage`, `animation_create`, `animation_manage`, `particle_manage` and the other
  `<domain>_manage` tools: everything else in a scene.
- `project_manage` (`set_main_scene`), `project_run`, `logs_read`, `game_manage`: run the
  game and read its errors. `editor_manage` with `op="game_eval"` evaluates GDScript in the
  running game (checked by Haskap first, like every script).
- `test_run` and `test_manage`: Godot AI's own test runner, for `res://tests/test_*.gd`
  suites (`@tool` then `extends McpTestSuite`, `test_*` methods, `assert_eq` and the like).
- `editor_manage` (selection, monitors, logs), `custom_manage` (tools other add-ons in the
  project register), `editor_reload_plugin` and `session_manage`: the editor itself.
- `editor_screenshot`: see your work.

Leave `addons/godot_ai` and the project's renderer as they are. `godot` (the same Godot) is on
your PATH for a headless check; run it under `timeout`.

When the task asks for it (and only then), two tools of the `godot-setup` server act on the
person's own computer, each after they said yes to exactly what it does: `client_manage` sets up
one of their AI apps to use Godot AI with their own Godot editor (`op="status"`, then
`op="configure"` or `"remove"` with `params={"client": id}`), and `update_godot_ai` installs Godot
AI's newest release for the next runs. Report what each one answered.

No network: Godot's asset library and any download are not available here. Make everything
from Godot's own nodes, meshes, materials and scripts.

## Deliver

1. Save every scene you make (`scene_save`), and make the main one the project's main scene
   (`project_manage` with `op="set_main_scene"`).
2. Save a picture of the result as `{outputs}/screenshot.png`:
   - a 3D scene: give it a `Camera3D` that frames the result and a light, then
     `editor_screenshot` with `source="cinematic"`, `width=960`, `height=540`,
     `include_image=false` and `save_to="res://screenshot.png"` (only a cinematic capture
     saves a file), and copy it with your shell: `cp screenshot.png {outputs}/screenshot.png`;
   - a 2D scene: from your shell, run a short `SceneTree` script with
     `timeout 120 godot --path . --rendering-driver opengl3 -s capture.gd` that instantiates the
     scene, waits a few frames and saves `root.get_texture().get_image()` there.
   Look at your work with `editor_screenshot` (`include_image=true`) as you go.

Rendering is in software here, so keep scenes modest. Finish with a one-paragraph summary of
what you made.

## The task
