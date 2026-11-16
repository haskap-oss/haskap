<!-- adapters/blender_mcp_adapter/brief.md
Purpose: What Blender MCP's host is told before the task: Blender is running with MCP for
  Blender connected, Poly Haven is its one library, and where the model, the scene and the
  preview go.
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
- `search_assets` and `import_asset` with `source: "polyhaven"`: Poly Haven's free CC0
  library of HDRIs (world lighting), PBR textures and models. Search first, then import by
  its ID. Use 1k or 2k resolution: larger files are slow to download and render here.

Poly Haven is the only library here. Sketchfab and Poly Pizza (they need an account) and the
model generators (Hyper3D, Hunyuan3D, Meshy, Tripo, World Labs) are not available, and the
rest of the network is closed. Model everything else yourself with primitives, modifiers,
`bmesh` and materials.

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
