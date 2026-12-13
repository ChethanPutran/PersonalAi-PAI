"""The admin panel's AI: a read-only troubleshooting assistant (see README.md)."""

from pai.admin_ai.assistant import AdminAssistant
from pai.admin_ai.tools import AdminTool, ToolError, build_tools, render_catalog

__all__ = ["AdminAssistant", "AdminTool", "ToolError", "build_tools", "render_catalog"]
