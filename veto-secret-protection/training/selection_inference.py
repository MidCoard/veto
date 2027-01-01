"""Render the plugin-owned source-only native invocation for offline selection checks."""

from pathlib import Path

RENDERER = "numbered-source-only"
PROMPT = Path(__file__).resolve().parents[1] / "src/main/resources/prompts/secret-agent.mdc"
SYSTEM = PROMPT.read_text(encoding="utf-8").split("---\n", 2)[2].rstrip()


def system_for(origin):
    kinds = {"The host-attributed source is user input.": "user input",
             "The host-attributed source is tool result.": "tool result"}
    return SYSTEM.replace("{{source_kind}}", kinds[origin])
