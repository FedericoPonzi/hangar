# Copilot Instructions for Godot Projects

Copy this file to `.github/copilot-instructions.md` in your Godot project
to improve Copilot's GDScript output quality.

---

## Project context

This is a Godot 4.x project using GDScript.

## Code style

- Use `snake_case` for variables, functions, and signals.
- Use `PascalCase` for class names and node types.
- Use `SCREAMING_SNAKE_CASE` for constants.
- Prefer static typing: `var speed: float = 100.0`, `func move(delta: float) -> void:`.
- Use `@onready` for node references: `@onready var sprite: Sprite2D = $Sprite2D`.
- Use `@export` for inspector-exposed properties.
- Prefer signals over direct method calls for decoupling nodes.
- Keep scripts focused — one responsibility per script.

## Godot conventions

- Scenes are `.tscn` files, scripts are `.gd` files.
- The project root contains `project.godot`.
- Use `preload()` for small, always-needed resources; `load()` for large or optional ones.
- Access the scene tree via `get_tree()`, not global references.
- Use `_ready()`, `_process(delta)`, `_physics_process(delta)`, `_input(event)` lifecycle methods.
- Prefer `move_and_slide()` for CharacterBody2D/3D movement.
- Use `class_name` to register custom types when needed.

## Error handling

- Check `is_instance_valid()` before accessing potentially freed nodes.
- Use `push_warning()` and `push_error()` for debug messages, not `print()` in production code.

## When using Godot MCP tools

- Use `launch_editor` to open the project in Godot for visual inspection.
- Use `run_project` to test changes and `get_debug_output` to check for errors.
- Always verify scripts compile by running the project after making changes.
