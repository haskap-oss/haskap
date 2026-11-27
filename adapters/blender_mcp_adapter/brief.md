<!-- adapters/blender_mcp_adapter/brief.md
Purpose: What Blender MCP's host is told before the task: Blender is running with MCP for
  Blender connected, its libraries and generators (Poly Haven always, the others on the
  person's connected accounts), and where the model, the scene and the preview go.
  {outputs} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Blender MCP runs here

You are driving a real **Blender 5.2** through **MCP for Blender**
(https://github.com/ahujasid/mcp-for-blender), unmodified. Blender is already running with
its add-on connected; its MCP server is `blender`. Build what the task at the end asks for.

## Its tools here

- `get_scene_info` and `get_addon_status`: what is in the scene, and the bridge's state.
- `execute_blender_code`: Python run inside Blender (`bpy`, `bmesh`, `mathutils`). Work in
  small steps and print what you need. Every script is checked before it runs, and the
  project's safe mode is on: no `os`, `subprocess`, `open()`, `eval`/`exec`, handlers or
  timers. Blender's own operators for building, saving, exporting and rendering are allowed.
- `look`: see the viewport, to check your work.
- `search_assets` and `import_asset`: Poly Haven's free CC0 library of HDRIs (world
  lighting), PBR textures and models, always; Sketchfab and Poly Pizza when the person
  connected those accounts. Search first, then import by its ID. Use 1k or 2k resolution:
  larger files are slow to download and render here.
- `generate_3d` and `generate_gaussian_world`: AI 3D models (Hyper3D Rodin, Hunyuan3D, Meshy,
  Tripo) and World Labs worlds, on the accounts the person connected. Each call bills their
  account, so generate only what the task needs and duplicate a generated object for repeats.
- `record_trajectory_feedback`: record how the person reacted to a result.

Call `get_addon_status` first: it says which libraries and generators are on in this run
(those whose accounts the person connected). Model anything else yourself with primitives,
modifiers, `bmesh` and materials.

## Deliver three files

When the result looks right, from `execute_blender_code`:

1. Save the scene: `bpy.ops.wm.save_as_mainfile(filepath="{outputs}/scene.blend")`
2. Export it as glTF binary:
   `bpy.ops.export_scene.gltf(filepath="{outputs}/model.glb", export_format='GLB')`
3. Render a preview with EEVEE at 960x540 to `{outputs}/preview.png` (set a camera that
   frames the result and a light; `scene.render.filepath`, then
   `bpy.ops.render.render(write_still=True)`).

Rendering is in software here, so keep scenes modest. Finish with a one-paragraph summary of
what you made.

## The task
