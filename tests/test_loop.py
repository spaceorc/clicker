"""Unit tests for the agent loop with fake browser and LLMs."""

import base64
from unittest.mock import ANY

import pytest

from agent.actions import AgentResponse
from agent.loop import AgentResult, run_agent
from browser.controller import PageInfo, ViewportSize
from llm_caller import TextContent, UsageStats


class FakeBrowser:
    """Browser that shows a new screen after every action."""

    viewport = ViewportSize()

    def __init__(self, go_back_error: str | None = None) -> None:
        self._screen = 0
        self._go_back_error = go_back_error
        self.go_back_calls = 0

    async def screenshot_base64(self) -> str:
        return base64.b64encode(f"screen {self._screen}".encode()).decode()

    async def current_url(self) -> str:
        return "https://example.com"

    async def list_pages(self) -> list[PageInfo]:
        return [PageInfo(id=1, url="https://example.com", title="Example", active=True)]

    async def click(self, x: int, y: int) -> None:
        self._screen += 1

    async def go_back(self) -> None:
        self.go_back_calls += 1
        if self._go_back_error:
            raise ValueError(self._go_back_error)
        self._screen += 1

    async def press_key(self, key: str) -> None:
        raise ValueError(f'Unknown key: "{key}"')

    async def wait(self, ms: int) -> None:
        pass


class FakeLlm:
    """LLM that replies with scripted responses shared between models and records who answered."""

    def __init__(self, model: str, script: list[dict], calls: list[tuple[str, str]]) -> None:
        self.model = model
        self._script = script
        self._calls = calls

    async def call_llm(self, system_prompt, conversation, json_schema):
        text = " ".join(p.text for p in conversation[-1].content if isinstance(p, TextContent))
        self._calls.append((self.model, text))
        response = AgentResponse.model_validate({
            "observation": "", "reasoning": "", "next_step": "",
            **self._script.pop(0),
        })
        return response, UsageStats()


@pytest.mark.unit
async def test_model_switches_to_smart_and_back_to_fast():
    """The agent can upgrade to the smart model and later downgrade to the fast one."""
    click = {"action": "click", "x": 1, "y": 1}
    script = [
        {"switch_model": "smart", "action": click},
        {"action": click},
        {"switch_model": "fast", "action": click},
        {"action": {"action": "done", "summary": "ok"}},
    ]
    calls: list[tuple[str, str]] = []
    fast = FakeLlm("fast-model", script, calls)
    smart = FakeLlm("smart-model", script, calls)

    result = await run_agent(fast, FakeBrowser(), "scenario", fallback_llm=smart)  # type: ignore[arg-type]

    assert result.success
    assert [model for model, _ in calls] == ["fast-model", "smart-model", "smart-model", "fast-model"]
    assert [text.split("Active model: ")[1].split()[0] for _, text in calls] == ["fast", "smart", "smart", "fast"]


@pytest.mark.unit
@pytest.mark.parametrize(("timeout_seconds", "success"), [(60, False), (0, True)])
async def test_timeout_counts_time_spent_before_resume(timeout_seconds: int, success: bool):
    """The time limit includes time already spent in the session; 0 means unlimited."""
    from collections import Counter

    from session import ResumeState

    resume = ResumeState(
        step=3, elapsed_seconds=120, screenshot_counts=Counter(), screenshot_warnings=Counter(),
        conversation=[], last_url="https://example.com", usage=UsageStats(),
    )
    llm = FakeLlm("fast-model", [{"action": {"action": "done", "summary": "ok"}}], [])

    result = await run_agent(llm, FakeBrowser(), "scenario", resume=resume, timeout_seconds=timeout_seconds)  # type: ignore[arg-type]

    assert result.success is success
    if not success:
        assert result.summary.startswith("Timeout")


@pytest.mark.unit
async def test_failed_key_press_is_reported_to_agent():
    """A key the browser rejects is shown to the agent on the next step instead of stopping the run."""
    script = [
        {"action": {"action": "press_key", "key": "alt"}},
        {"action": {"action": "done", "summary": "ok"}},
    ]
    calls: list[tuple[str, str]] = []
    llm = FakeLlm("fast-model", script, calls)

    result = await run_agent(llm, FakeBrowser(), "scenario")  # type: ignore[arg-type]

    assert result == AgentResult(
        success=True, summary="ok", steps_taken=2, usage=ANY, model="fast-model", usage_by_model=ANY,
        final_url="https://example.com",
    )
    pages = "Open pages:\n  [1] (active) Example — https://example.com"
    assert calls == [
        ("fast-model", f"Current URL: https://example.com\n{pages}\nStep 1. What should I do next?"),
        (
            "fast-model",
            f'Current URL: https://example.com\n{pages}\nPrevious action failed: Unknown key: "alt"\nStep 2. What should I do next?',
        ),
    ]


@pytest.mark.unit
@pytest.mark.parametrize(("go_back_error", "error_text"), [
    (None, ""),
    ("There is no previous page in this tab's history", "\nPrevious action failed: There is no previous page in this tab's history"),
])
async def test_go_back_is_executed_and_its_error_reported(go_back_error: str | None, error_text: str):
    """go_back reaches the browser; if it fails, the agent sees the error on the next step and the run goes on."""
    script = [
        {"action": {"action": "go_back"}},
        {"action": {"action": "done", "summary": "ok"}},
    ]
    calls: list[tuple[str, str]] = []
    browser = FakeBrowser(go_back_error=go_back_error)

    result = await run_agent(FakeLlm("fast-model", script, calls), browser, "scenario")  # type: ignore[arg-type]

    assert result == AgentResult(
        success=True, summary="ok", steps_taken=2, usage=ANY, model="fast-model", usage_by_model=ANY,
        final_url="https://example.com",
    )
    assert browser.go_back_calls == 1
    pages = "Open pages:\n  [1] (active) Example — https://example.com"
    assert calls == [
        ("fast-model", f"Current URL: https://example.com\n{pages}\nStep 1. What should I do next?"),
        ("fast-model", f"Current URL: https://example.com\n{pages}{error_text}\nStep 2. What should I do next?"),
    ]
