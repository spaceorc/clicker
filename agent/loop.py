"""Core agent loop: screenshot -> LLM -> action -> execute."""

import asyncio
import base64
import hashlib
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import console as console_output
from browser.controller import BrowserController
from llm_caller import ConversationMessage, ImageContent, LlmCaller, MessageRole, TextContent, UsageStats
from session import ResumeState

from .actions import (
    AgentResponse,
    ClickAction,
    DoneAction,
    DoubleClickAction,
    DragAction,
    FailAction,
    GoBackAction,
    PressKeyAction,
    ScrollAction,
    SwitchPageAction,
    TypeAction,
    WaitAction,
)
from .prompts import build_system_prompt

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AgentResult:
    """Result of an agent run."""

    success: bool
    summary: str
    steps_taken: int
    usage: UsageStats
    model: str = ""
    usage_by_model: dict[str, UsageStats] = field(default_factory=dict)
    final_url: str = ""


_POST_ACTION_DELAY_MS = 2000
_COMPRESS_THRESHOLD = 50  # compress when conversation reaches this many messages
_COMPRESS_KEEP_RECENT = 10  # keep this many recent messages after compression
_STUCK_SCREENSHOT_LIMIT = 5  # same screenshot seen this many times = stuck


async def _execute_action(browser: BrowserController, action: AgentResponse) -> str | None:
    """Execute an action on the browser, then wait for the page to settle.

    Returns an error message for the agent if the action could not be executed.
    """
    act = action.action
    match act:
        case ClickAction():
            await browser.click(act.x, act.y)
        case DoubleClickAction():
            await browser.double_click(act.x, act.y)
        case TypeAction():
            await browser.type_text(act.text)
        case PressKeyAction():
            try:
                await browser.press_key(act.key)
            except ValueError as e:
                return str(e)
        case ScrollAction():
            await browser.scroll(act.x, act.y, act.delta_x, act.delta_y)
        case DragAction():
            await browser.drag(act.from_x, act.from_y, act.to_x, act.to_y)
        case GoBackAction():
            try:
                await browser.go_back()
            except ValueError as e:
                return str(e)
        case WaitAction():
            await browser.wait(act.ms)
            return None  # already waited, skip post-action delay
        case SwitchPageAction():
            try:
                await browser.switch_page(act.page_id)
            except ValueError as e:
                return str(e)
            return None  # page is already loaded, no delay needed
        case DoneAction() | FailAction():
            return None  # terminal actions, no delay needed

    await browser.wait(_POST_ACTION_DELAY_MS)
    return None


async def _describe_pages(browser: BrowserController) -> str:
    """Describe open pages for the agent."""
    lines = ["Open pages:"]
    for info in await browser.list_pages():
        marker = " (active)" if info.active else ""
        lines.append(f"  [{info.id}]{marker} {info.title or '(no title)'} — {info.url}")
    return "\n".join(lines)


def _compress_conversation(conversation: list[ConversationMessage]) -> list[ConversationMessage]:
    """Compress old conversation messages into a summary, keeping recent ones."""
    if len(conversation) <= _COMPRESS_THRESHOLD:
        return conversation

    to_compress = conversation[:-_COMPRESS_KEEP_RECENT]
    to_keep = conversation[-_COMPRESS_KEEP_RECENT:]

    # Build summary from old assistant messages
    summary_lines: list[str] = ["Summary of previous steps:"]
    step_num = 0
    for msg in to_compress:
        if msg.role == MessageRole.ASSISTANT and isinstance(msg.content, str):
            step_num += 1
            try:
                data = json.loads(msg.content)
                obs = data.get("observation", "")[:150]
                action = data.get("action", {})
                summary_lines.append(f"  Step {step_num}: [{action.get('action', '?')}] {obs}")
            except (json.JSONDecodeError, AttributeError):
                summary_lines.append(f"  Step {step_num}: {msg.content[:150]}")

    summary_text = "\n".join(summary_lines)
    logger.info("Compressed %d messages into summary (%d chars)", len(to_compress), len(summary_text))

    summary_msg = ConversationMessage(role=MessageRole.USER, content=summary_text)

    # Ensure conversation starts with user message and alternates properly
    result = [summary_msg]
    # Need a dummy assistant response after summary to maintain alternation
    result.append(ConversationMessage(
        role=MessageRole.ASSISTANT,
        content='{"observation": "Understood the summary of previous steps.", "reasoning": "Continuing from where we left off.", "action": {"action": "wait", "ms": 0}}',
    ))
    result.extend(to_keep)
    return result


async def run_agent(
    llm: LlmCaller,
    browser: BrowserController,
    scenario: str,
    max_steps: int = 0,
    screenshots_dir: Path | None = None,
    on_step_done: Callable[[ResumeState], None] | None = None,
    resume: ResumeState | None = None,
    fallback_llm: LlmCaller | None = None,
    timeout_seconds: int = 30 * 60,
) -> AgentResult:
    """Run the agent loop.

    Assumes the browser is already navigated to the starting page.

    Args:
        llm: LLM caller instance
        browser: Browser controller instance
        scenario: Goal/scenario to accomplish
        max_steps: Maximum number of steps (0 = unlimited)
        screenshots_dir: If set, save each step's screenshot as PNG here
        on_step_done: Callback invoked after each step with current state snapshot
        resume: If provided, resume from this state instead of starting fresh
        fallback_llm: Optional fallback LLM to use when primary model gets stuck
        timeout_seconds: Total time limit, counting time spent before a resume (0 = unlimited)

    Returns:
        AgentResult with success status, summary, steps taken, and usage
    """
    system_prompt = build_system_prompt(scenario, browser.viewport.width, browser.viewport.height)

    if resume:
        conversation = resume.conversation
        screenshot_counts = resume.screenshot_counts
        screenshot_warnings = resume.screenshot_warnings
        start_time = time.monotonic() - resume.elapsed_seconds
        step = resume.step
        total_usage = resume.usage

        # Inject resume note into conversation
        conversation.append(ConversationMessage(
            role=MessageRole.USER,
            content=(
                "Session resumed. The browser has been restarted and navigated to the last known URL. "
                "A fresh screenshot will follow. Continue from where you left off."
            ),
        ))
        conversation.append(ConversationMessage(
            role=MessageRole.ASSISTANT,
            content='{"observation": "Session resumed successfully.", "reasoning": "Continuing from the resumed state.", "next_step": "Taking a fresh look at the current page", "action": {"action": "wait", "ms": 0}}',
        ))
    else:
        conversation = []
        screenshot_counts = Counter()
        screenshot_warnings = Counter()
        start_time = time.monotonic()
        step = 0
        total_usage = UsageStats()

    if screenshots_dir is not None:
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        logger.info("Saving screenshots to %s", screenshots_dir)

    # Track whether we've switched to fallback model
    using_fallback = False
    primary_llm = llm  # Save reference to primary model

    # If resuming with smart mode enabled, start with fallback
    if resume and resume.use_smart_model and fallback_llm is not None:
        logger.info("Session has smart mode enabled, using fallback model: %s", fallback_llm.model)
        llm = fallback_llm
        using_fallback = True

    # Track usage separately by model
    usage_by_model: dict[str, UsageStats] = dict(resume.usage_by_model) if resume else {}

    # Track last screenshot hash to detect when we've unstuck
    last_screenshot_hash: str | None = None

    # Track if smart mode was permanently requested
    smart_mode_requested = resume.use_smart_model if resume else False

    action_error: str | None = None

    try:
        while True:
            step += 1

            if max_steps > 0 and step > max_steps:
                final_url = await browser.current_url()
                return AgentResult(success=False, summary=f"Max steps ({max_steps}) exceeded", steps_taken=step - 1, usage=total_usage, model=llm.model, usage_by_model=usage_by_model, final_url=final_url)

            elapsed = time.monotonic() - start_time
            if timeout_seconds > 0 and elapsed > timeout_seconds:
                logger.warning("Timeout after %.0f seconds", elapsed)
                final_url = await browser.current_url()
                return AgentResult(success=False, summary=f"Timeout after {int(elapsed)}s", steps_taken=step - 1, usage=total_usage, model=llm.model, usage_by_model=usage_by_model, final_url=final_url)

            # Take screenshot
            screenshot_b64 = await browser.screenshot_base64()
            current_url = await browser.current_url()

            if screenshots_dir is not None:
                (screenshots_dir / f"step_{step:03d}.png").write_bytes(base64.b64decode(screenshot_b64))

            # Track screenshot repeats
            screenshot_hash = hashlib.md5(screenshot_b64.encode()).hexdigest()
            screenshot_counts[screenshot_hash] += 1
            repeat_count = screenshot_counts[screenshot_hash]

            # If using fallback (due to stuck, not smart mode) and screenshot changed, switch back to primary
            if using_fallback and not smart_mode_requested and last_screenshot_hash and screenshot_hash != last_screenshot_hash:
                logger.info("Screenshot changed, switching back to primary model: %s", primary_llm.model)
                console_output.model_switch(llm.model, primary_llm.model, "Successfully unstuck")
                llm = primary_llm
                using_fallback = False

            last_screenshot_hash = screenshot_hash

            console_output.step_start(step, llm.model)

            stuck_hint = ""
            if repeat_count >= _STUCK_SCREENSHOT_LIMIT:
                screenshot_warnings[screenshot_hash] += 1
                warnings_given = screenshot_warnings[screenshot_hash]
                logger.warning("Same screenshot seen %d times, warned %d/3", repeat_count, warnings_given)
                console_output.step_warning(f"Same screen seen {repeat_count} times — warning {warnings_given}/3")

                # Switch to fallback model on first stuck warning if available
                if warnings_given == 1 and fallback_llm is not None and not using_fallback:
                    logger.info("Switching to fallback model: %s", fallback_llm.model)
                    console_output.model_switch(llm.model, fallback_llm.model, "Agent appears stuck")

                    # Compress old conversation history using LLM summary before switching
                    max_recent_messages = 150
                    if len(conversation) > max_recent_messages:
                        logger.info("Compressing conversation history using LLM summary")

                        # Use primary (cheap) model to create summary
                        old_messages = conversation[:-max_recent_messages]
                        summary_prompt = (
                            "Summarize the following agent conversation history. Focus on:\n"
                            "- What actions were attempted (especially click coordinates)\n"
                            "- What URLs/pages were visited\n"
                            "- What worked and what didn't\n"
                            "- Any patterns in failures\n"
                            "Keep it concise (200-300 words max)."
                        )

                        # Build summary request
                        summary_conversation = [
                            ConversationMessage(role=MessageRole.USER, content=summary_prompt),
                        ]
                        for msg in old_messages:
                            if isinstance(msg.content, str):
                                summary_conversation.append(msg)
                            # Skip image messages in summary

                        try:
                            summary_response, _ = await llm.call_llm("You are a helpful assistant.", summary_conversation, str)
                            summary_text = summary_response if isinstance(summary_response, str) else "Summary generation failed."

                            # Replace old messages with summary
                            summary_message = ConversationMessage(
                                role=MessageRole.USER,
                                content=f"[SUMMARY OF PREVIOUS ACTIONS]\n{summary_text}\n[END OF SUMMARY - RECENT ACTIONS FOLLOW]"
                            )
                            conversation = [summary_message] + conversation[-max_recent_messages:]
                            logger.info("Compressed %d old messages into summary", len(old_messages))
                        except Exception as e:
                            logger.warning("Failed to generate summary, keeping recent messages only: %s", e)
                            conversation = conversation[-max_recent_messages:]

                    llm = fallback_llm
                    using_fallback = True

                    # Add a hint to try the same approach more carefully
                    stuck_hint += (
                        f"\n\nNOTE: Fallback model activated. Previous attempts are shown above. "
                        f"Try repeating the same actions (especially clicks at the same coordinates) "
                        f"but with slight variations or wait longer for page response."
                    )

                if warnings_given > 3:
                    logger.error("Agent ignored 3 stuck warnings for this screen — force stopping")
                    return AgentResult(success=False, summary="Force stopped: stuck on the same screen", steps_taken=step, usage=total_usage, model=llm.model, usage_by_model=usage_by_model, final_url=current_url)
                stuck_hint = (
                    f"\n\nWARNING ({warnings_given}/3): This exact screen has appeared {repeat_count} times already. "
                    "You are stuck. Try a COMPLETELY different approach, or use the fail action if you cannot proceed. "
                    "You will be force-stopped after 3 warnings."
                )

            # Build user message with screenshot
            step_label = f"Step {step}" if max_steps == 0 else f"Step {step}/{max_steps}"
            pages_text = await _describe_pages(browser)
            error_text = f"\nPrevious action failed: {action_error}" if action_error else ""
            action_error = None
            model_text = f"\nActive model: {'smart' if using_fallback else 'fast'}" if fallback_llm is not None else ""
            user_message = ConversationMessage(
                role=MessageRole.USER,
                content=[
                    ImageContent(data=screenshot_b64, media_type="image/png"),
                    TextContent(text=f"Current URL: {current_url}\n{pages_text}{error_text}{model_text}\n{step_label}. What should I do next?{stuck_hint}"),
                ],
            )
            conversation.append(user_message)

            # Call LLM
            logger.info("%s — calling LLM...", step_label)
            response, step_usage = await llm.call_llm(system_prompt, conversation, AgentResponse)
            total_usage += step_usage

            # Track usage by model
            if llm.model not in usage_by_model:
                usage_by_model[llm.model] = UsageStats()
            usage_by_model[llm.model] += step_usage

            console_output.step_usage(step_usage, llm.model, total_usage, usage_by_model)

            if not isinstance(response, AgentResponse):
                logger.error("Unexpected response type: %s", type(response))
                return AgentResult(success=False, summary=f"Unexpected LLM response: {response}", steps_taken=step, usage=total_usage, model=llm.model, usage_by_model=usage_by_model, final_url=current_url)

            logger.info("  observation: %s", response.observation[:100])
            logger.info("  reasoning: %s", response.reasoning[:100])
            logger.info("  next_step: %s", response.next_step)
            logger.info("  action: %s", response.action)
            if response.estimated_steps_remaining is not None:
                logger.info("  estimated_steps_remaining: %d", response.estimated_steps_remaining)

            console_output.step_action(response.next_step, str(response.action), response.reasoning, response.estimated_steps_remaining)

            # Model-requested switch between the fast (primary) and smart (fallback) models
            if response.switch_model == "smart" and fallback_llm is not None and not smart_mode_requested:
                logger.info("Model requested smart mode, switching to: %s", fallback_llm.model)
                console_output.model_switch(llm.model, fallback_llm.model, "Critical task - model requested upgrade")
                llm = fallback_llm
                using_fallback = True
                smart_mode_requested = True
            elif response.switch_model == "fast" and using_fallback:
                logger.info("Model requested fast mode, switching to: %s", primary_llm.model)
                console_output.model_switch(llm.model, primary_llm.model, "Critical part over - model requested downgrade")
                llm = primary_llm
                using_fallback = False
                smart_mode_requested = False

            # Store assistant response as plain text to save tokens
            conversation.append(ConversationMessage(
                role=MessageRole.ASSISTANT,
                content=response.model_dump_json(),
            ))

            # Replace previous user messages that had images with text-only versions to save tokens
            if len(conversation) >= 4:
                old_msg = conversation[-3]
                if old_msg.role == MessageRole.USER and isinstance(old_msg.content, list):
                    text_parts = [p.text for p in old_msg.content if isinstance(p, TextContent)]
                    conversation[-3] = ConversationMessage(
                        role=MessageRole.USER,
                        content="[screenshot omitted] " + " ".join(text_parts),
                    )

            # Compress old conversation if it's getting too long
            conversation = _compress_conversation(conversation)

            # Check for terminal actions
            if isinstance(response.action, DoneAction):
                logger.info("Scenario completed: %s", response.action.summary)
                if on_step_done:
                    on_step_done(ResumeState(
                        step=step, elapsed_seconds=time.monotonic() - start_time,
                        screenshot_counts=screenshot_counts, screenshot_warnings=screenshot_warnings,
                        conversation=conversation, last_url=current_url, usage=total_usage,
                        use_smart_model=smart_mode_requested, usage_by_model=usage_by_model,
                    ))
                return AgentResult(success=True, summary=response.action.summary, steps_taken=step, usage=total_usage, model=llm.model, usage_by_model=usage_by_model, final_url=current_url)

            if isinstance(response.action, FailAction):
                logger.warning("Scenario failed: %s", response.action.reason)
                if on_step_done:
                    on_step_done(ResumeState(
                        step=step, elapsed_seconds=time.monotonic() - start_time,
                        screenshot_counts=screenshot_counts, screenshot_warnings=screenshot_warnings,
                        conversation=conversation, last_url=current_url, usage=total_usage,
                        use_smart_model=smart_mode_requested, usage_by_model=usage_by_model,
                    ))
                return AgentResult(success=False, summary=response.action.reason, steps_taken=step, usage=total_usage, model=llm.model, usage_by_model=usage_by_model, final_url=current_url)

            # Execute the action
            action_error = await _execute_action(browser, response)
            if action_error:
                logger.warning("Action failed: %s", action_error)

            # Notify callback after action execution
            if on_step_done:
                on_step_done(ResumeState(
                    step=step, elapsed_seconds=time.monotonic() - start_time,
                    screenshot_counts=screenshot_counts, screenshot_warnings=screenshot_warnings,
                    conversation=conversation, last_url=await browser.current_url(), usage=total_usage,
                    use_smart_model=smart_mode_requested, usage_by_model=usage_by_model,
                ))
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("Agent interrupted by user")
        # Save final state before raising
        current_url = await browser.current_url()
        if on_step_done:
            on_step_done(ResumeState(
                step=step, elapsed_seconds=time.monotonic() - start_time,
                screenshot_counts=screenshot_counts, screenshot_warnings=screenshot_warnings,
                conversation=conversation, last_url=current_url, usage=total_usage,
                use_smart_model=smart_mode_requested, usage_by_model=usage_by_model,
            ))
        raise
