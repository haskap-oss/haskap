# adapters/godot_ai_adapter/shim/haskap_clients.gd
# Purpose: Runs Godot AI's own set-up of AI apps (addons/godot_ai/client_configurator.gd, what its dock's
#   Configure and Remove and its client_manage tool call), unmodified, without an editor:
#   Haskap's sender (sender.py) runs it in a jail with no network, whose HOME is a copy holding
#   only the settings files of the app the person picked. It reads a request (JSON) from the
#   file named after "--" and writes its answer to the second one:
#     {"do": "describe"}: each app Godot AI knows, with where its settings are on this system;
#     {"do": "status", "clients": [ids], "context", "launch"}: whether each is set up;
#     {"do": "configure" | "remove", "client", "context", "launch"}: does it, on those copies.
#   "context" is Godot AI's launch context (ports, telemetry, version), "launch" its discovery's answers
#   (where uvx is on the person's computer), which this jail cannot look up itself.
# Used by: adapters/godot_ai_adapter/sender.py. Run as `godot --headless --path <project> -s`.
extends SceneTree

const Configurator := preload("res://addons/godot_ai/client_configurator.gd")
const Registry := preload("res://addons/godot_ai/clients/_registry.gd")
const Paths := preload("res://addons/godot_ai/clients/_path_template.gd")


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	var request: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(args[0]))
	var answer: Dictionary
	match str(request.get("do", "")):
		"describe":
			answer = {"clients": _describe()}
		"status":
			var context := _launch(request)
			answer = {"clients": {}}
			for id in request["clients"]:
				answer["clients"][id] = _status(str(id), context)
		_:
			var context := _launch(request)
			var id := str(request["client"])
			var url := str(context["server_url"])
			var client = Registry.get_by_id(id)
			answer = (Configurator.configure(id, url, context, false)
				if request["do"] == "configure" else Configurator.remove(id, url, context))
			answer["manual"] = Configurator.ManualCommand.build(
				client, Configurator.SERVER_NAME, url, client.resolved_config_path(),
				Configurator.launch_for_client(client, Configurator.resolve_attach_launch(context)),
				PackedStringArray())
			answer["after"] = _status(id, context)
	var out := FileAccess.open(args[1], FileAccess.WRITE)
	out.store_string(JSON.stringify(answer))
	out.close()
	quit()


# Gives Godot AI's launch discovery the answers found on the person's computer ("launch"), as its own
# discovery keeps them.
# Returns: The launch context, as Godot AI's calls take it.
func _launch(request: Dictionary) -> Dictionary:
	var context: Dictionary = request["context"]
	for port in ["http_port", "ws_port"]:
		context[port] = int(context[port])
	context["plugin_version"] = Configurator.get_plugin_version()
	context["platform"] = OS.get_name()
	context["project_roots"] = PackedStringArray()
	context["owner_project"] = ""
	context["external_client_cwd"] = ""
	Configurator._attach_launch_cache[Configurator._attach_launch_cache_key(context)] = (
		Configurator._resolve_attach_launch_uncached(context, request["launch"]))
	return context


# Returns: {"status", "error", "installed", "path"} of app `id`, as Godot AI sees its settings here.
func _status(id: String, context: Dictionary) -> Dictionary:
	var client = Registry.get_by_id(id)
	var got: Dictionary = Configurator.check_status_details_for_url_with_cli_path(
		id, str(context["server_url"]), "", context)
	return {
		"status": McpClient.status_label(got.get("status", McpClient.Status.ERROR)),
		"error": str(got.get("error_msg", "")),
		"installed": client.is_installed(),
		"path": client.resolved_config_path(),
	}


# Returns: Each app Godot AI knows: {"id", "name", "automatic", "files" (its settings' templates on this
#   system), "marks" (what says it is installed), "file_env", "home_env", "home_env_subpath", "commands"}.
func _describe() -> Array:
	var out := []
	for id in Registry.ids():
		var c = Registry.get_by_id(id)
		var files := []
		for templates in [c.path_template, c.config_path_candidates, c.config_merge_path_templates]:
			var key := Paths.platform_key(templates)
			if key.is_empty():
				continue
			for t in ([templates[key]] if templates[key] is String else templates[key]):
				if not files.has(str(t)):
					files.append(str(t))
		out.append({
			"id": c.id, "name": c.display_name, "automatic": c.automatic_config_edits,
			"files": files, "marks": Array(c.detect_paths), "file_env": c.config_file_env,
			"home_env": c.config_home_env, "home_env_subpath": c.config_home_env_subpath,
			"scope_globs": Array(c.config_scope_globs), "scope_envs": Array(c.config_scope_envs),
			"commands": Array(c.cli_names),
		})
	return out
