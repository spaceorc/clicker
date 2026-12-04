# Tests

## Running tests

```bash
# Install test dependencies
uv sync --dev

# Run unit and browser tests (fast, no API calls, parallel execution)
make test

# Run integration tests (slow, makes real LLM API calls, parallel execution)
make test-integration

# Run all tests in parallel
uv run pytest -v -n auto

# Run specific test
uv run pytest tests/test_integration.py::test_wikipedia_search -v

# Run tests without parallelization (for debugging)
uv run pytest -v
```

**Parallel execution:** Tests use `pytest-xdist` with `-n auto` flag for automatic CPU core detection and parallel execution. This speeds up test suites significantly.

## Test types

### Unit tests
- Fast (< 1 second)
- No external dependencies
- No API calls
- Run in CI on every commit

**TODO**: Add unit tests for:
- `llm_caller/pricing.py` - cost calculations
- `session.py` - serialization/deserialization
- `agent/actions.py` - Pydantic model validation
- Schema conversion (Gemini/OpenAI)

### Browser tests
- `tests/test_browser.py`, not marked `unit` or `integration`
- Drive a real headless Chromium (the `browser` fixture) on local `data:` URLs or routed fake hosts, no network
- No API calls; run by `make test` (a few seconds)

### Integration tests
- Slow (30-60 seconds each)
- Make real LLM API calls (~$0.01-0.05 per test)
- Require valid credentials
- Run manually or in nightly CI builds

**Current integration tests:**
- `test_navigate_to_wikipedia` - Google → Wikipedia navigation
- `test_wikipedia_direct_read` - Read Wikipedia content
- `test_simple_form_interaction` - Fill and submit HTML form
- `test_agent_handles_failure_gracefully` - Fail on impossible tasks

## Cost estimates

Integration test suite: ~$0.20 per run (4 tests × $0.05)

To minimize costs:
- Use Haiku as default test model (configured in conftest.py)
- Set low `max_steps` limits
- Use simple, predictable scenarios
