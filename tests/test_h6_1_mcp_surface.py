"""H6-1: the gateway surface must match the bridge whitelist (no drift, no extras).

Static check only: the gateway runs in its own venv with the official MCP SDK, so the
main test suite must not import it.
"""
import ast
import pathlib

from api.main import MCP_BRIDGE_TOOLS

SERVER = pathlib.Path(__file__).resolve().parents[1] / "mcp_server/cartcare_mcp/server.py"


def _gateway_tools() -> dict[str, str]:
    tree = ast.parse(SERVER.read_text(encoding="utf-8"))
    tools = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            target = getattr(decorator, "func", decorator)
            if getattr(target, "attr", None) == "tool":
                bridge_call = next(
                    (inner for inner in ast.walk(node)
                     if isinstance(inner, ast.Call) and getattr(inner.func, "id", "") == "_result"),
                    None)
                exposed = (bridge_call.args[0].value if bridge_call and bridge_call.args
                           and isinstance(bridge_call.args[0], ast.Constant) else "")
                tools[node.name] = exposed
    return tools


def test_gateway_exposes_exactly_the_bridge_whitelist():
    exposed = _gateway_tools()
    assert set(exposed) == set(MCP_BRIDGE_TOOLS), (set(exposed) ^ set(MCP_BRIDGE_TOOLS))
    assert all(exposed[name] == name for name in exposed)


def test_gateway_declares_risk_level_in_every_tool_description():
    source = SERVER.read_text(encoding="utf-8")
    tools = _gateway_tools()
    for name in tools:
        section = source.split(f"def {name}(", 1)[1][:400]
        assert "Risk:" in section, name
