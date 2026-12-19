"""LinArt CAD agent tools for SolidCraft: a small modelling vocabulary for AI agents, local ones too."""
from .tools import Cad, CadError, SYSTEM_PROMPT, TOOLS, openai_tools, tool_specs

__all__ = ["Cad", "CadError", "SYSTEM_PROMPT", "TOOLS", "openai_tools", "tool_specs"]
__version__ = "0.1.0"
