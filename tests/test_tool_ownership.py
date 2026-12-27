"""Offline checks for AstrBot's module-based ownership and name-based replacement."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture(params=["astrbot.api", "astrbot.core.agent.tool"])
def tools(monkeypatch, request):
    for name in (
        "astrbot", "astrbot.api", "astrbot.api.message_components", "astrbot.api.event",
        "astrbot.core", "astrbot.core.agent", "astrbot.core.agent.tool",
    ):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    sys.modules["astrbot.api.event"].MessageChain = list
    api = sys.modules[request.param]
    api.FunctionTool = SimpleNamespace

    class ToolSet:
        def __init__(self, tools):
            self.tools = tools

    api.ToolSet = ToolSet
    path = Path(__file__).resolve().parents[1] / "core" / "ai_tools.py"
    spec = importlib.util.spec_from_file_location("core._ownership_ai_tools", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


class Context:
    def __init__(self):
        self.func_list = []

    def get_llm_tool_manager(self):
        return self

    def add_llm_tools(self, *tools):
        # Context.add_llm_tools derives the batch owner from the first tool
        # instance and would replace any previous tool with the same name.
        owner = tools[0].__module__
        for tool in tools:
            self.func_list[:] = [old for old in self.func_list if old.name != tool.name]
            tool.handler_module_path = owner
            self.func_list.append(tool)


def _plugin(context, settings):
    return SimpleNamespace(
        context=context,
        service=SimpleNamespace(
            value=lambda section, key, default: settings.get(key, default),
            int_value=lambda section, key, default, **kwargs: default,
            logger=Mock(),
        ),
    )


def test_register_reload_disable_and_legacy_names(tools):
    context = Context()
    settings = {"enabled": True, "enabled_tools": list(tools.TOOL_NAMES[:8])}
    plugin = _plugin(context, settings)
    tools.register_ai_tools(plugin)
    first = context.func_list.copy()
    assert {tool.name for tool in first} == set(tools.TOOL_NAMES) - tools.MUTATION_TOOL_NAMES
    assert all(tool.handler_module_path == tools.__name__ for tool in first)
    settings["enabled_tools"] = ["ark_calendar_today"]
    tools.register_ai_tools(plugin)
    assert [tool.name for tool in context.func_list] == ["ark_calendar_today"]
    assert all(context.func_list[0] is not old for old in first)
    settings["enabled"] = False
    tools.register_ai_tools(plugin)
    assert not context.func_list
    tools.unregister_ai_tools(plugin)


def test_foreign_names_survive_registration_replacement_and_late_unload(tools):
    context = Context()
    foreign = SimpleNamespace(name="ark_calendar_today", active=False)
    context.func_list.append(foreign)
    settings = {"enabled_tools": ["ark_calendar_today", "ark_calendar_events"]}
    plugin = _plugin(context, settings)
    tools.register_ai_tools(plugin)
    assert context.func_list == [foreign]
    settings["enabled"] = True
    tools.register_ai_tools(plugin)
    assert len(context.func_list) == 2
    assert context.func_list[0] is foreign
    own = context.func_list[1]
    assert own.name == "ark_calendar_events"
    # Even an equal-but-distinct object placed before ours must survive.
    twin = SimpleNamespace(**vars(own))
    context.func_list.insert(0, twin)
    tools.unregister_ai_tools(plugin)
    assert len(context.func_list) == 2
    assert context.func_list[0] is twin
    assert context.func_list[1] is foreign
    context.func_list.clear()
    tools.register_ai_tools(plugin)
    context.func_list.clear()  # Framework detached the old instance first.
    replacement = _plugin(context, settings)
    tools.register_ai_tools(replacement)
    current = context.func_list.copy()
    tools.unregister_ai_tools(plugin)
    assert len(current) == len(context.func_list) == 2
    assert all(a is b for a, b in zip(current, context.func_list))


def test_partial_registration_is_rolled_back(tools):
    context = Context()
    plugin = _plugin(context, {"enabled": True})
    foreign = SimpleNamespace(name="external")
    context.func_list.append(foreign)

    def partial(*batch):
        context.func_list.append(batch[0])
        raise RuntimeError("registration failed")

    context.add_llm_tools = partial
    with pytest.raises(RuntimeError, match="registration failed"):
        tools.register_ai_tools(plugin)
    assert context.func_list == [foreign]
    assert not plugin._registered_ai_tools


def test_old_confirmed_flag_only_requests_a_preview(tools):
    plugin = _plugin(Context(), {"allow_subscription_mutations": True})
    plugin.ai_confirmation = SimpleNamespace(preview=AsyncMock(return_value={"preview": True}))
    event = object()
    for tool in tools.build_ai_tools(plugin).tools:
        if tool.name not in tools.MUTATION_TOOL_NAMES:
            continue
        assert "confirmed" not in tool.parameters["properties"]
        result = asyncio.run(tool.handler(event, item_name="寻访", confirmed=True))
        assert json.loads(result) == {"preview": True}
    assert [call.args for call in plugin.ai_confirmation.preview.await_args_list] == [
        (event, "subscribe", "寻访", "12:00"),
        (event, "unsubscribe", "寻访"),
    ]
