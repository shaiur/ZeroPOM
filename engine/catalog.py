"""Action catalog: every public block, generated from the block modules' signatures.

The catalog is the single source of truth for what an AI-generated plan may call.
"""

import inspect

from blocks import api_blocks, check_blocks, macro_blocks, ui_blocks
from blocks.telemetry import FIXTURE_PARAMS

BLOCK_MODULES = {"ui": ui_blocks, "api": api_blocks, "check": check_blocks, "macro": macro_blocks}

# Parameters that locate an element. Only these get the schema's "no selectors" rules.
LOCATOR_PARAMS = {"text", "label", "row_text", "button_text", "within", "option", "column"}


def _describe_action(module_name: str, fn) -> dict:
    """Turn one block's signature into its catalog entry."""
    signature = inspect.signature(fn)
    params = list(signature.parameters.values())
    fixture = params[0].name if params and params[0].name in FIXTURE_PARAMS else None
    if fixture:
        params = params[1:]
    return {
        "module": module_name,
        "fixture": fixture,
        "required": [p.name for p in params if p.default is inspect.Parameter.empty],
        "optional": {p.name: p.default for p in params if p.default is not inspect.Parameter.empty},
        "returns": signature.return_annotation not in (None, inspect.Signature.empty),
        "doc": (inspect.getdoc(fn) or "").split("\n")[0],
    }


def _build_actions() -> dict[str, dict]:
    """Register each public @step_logger function as '<namespace>.<function>', in source order."""
    actions = {}
    for namespace, module in BLOCK_MODULES.items():
        module_name = module.__name__.rsplit(".", 1)[-1]
        for name, fn in vars(module).items():
            is_own_block = getattr(fn, "_zeropom_block", False) and fn.__module__ == module.__name__
            if is_own_block and not name.startswith("_"):
                actions[f"{namespace}.{name}"] = _describe_action(module_name, fn)
    return actions


ACTIONS: dict[str, dict] = _build_actions()


def catalog_text() -> str:
    """One compact line per action: the prompt-ready catalog for the AI generator."""
    lines = []
    for name, action in ACTIONS.items():
        params = action["required"] + [f"{arg}={default!r}" for arg, default in action["optional"].items()]
        returns = " -> value" if action["returns"] else ""
        lines.append(f"{name}({', '.join(params)}){returns} — {action['doc']}")
    return "\n".join(lines)
