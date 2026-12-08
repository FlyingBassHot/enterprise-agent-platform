from app.core.output_limit import (
    OUTPUT_TOKEN_FALLBACK,
    fit_output_limit,
    fit_thinking_budget,
)


def test_fit_output_limit_uses_fallback_and_context_room() -> None:
    assert fit_output_limit(None, 65536) == OUTPUT_TOKEN_FALLBACK
    assert fit_output_limit(16384, 65536) == 16384
    assert fit_output_limit(32000, 65536, 26515) == 32000
    assert fit_output_limit(32000, 8192, 7000) == 1110
    assert fit_output_limit(999999, 65536) == min(999999, 256000)


def test_thinking_budget_is_capped_at_half_output() -> None:
    assert fit_thinking_budget(4096, 8192) == 4096
    assert fit_thinking_budget(8192, 8192) == 4096
    assert fit_thinking_budget(16384, 32000) == 16000
    assert fit_thinking_budget(20000, 32000) == 16000
    assert fit_thinking_budget(None, 32000) is None
