"""The session's own bookkeeping, without a robot."""

import pytest

from hiui.robot.session import loop_period


def test_loop_rate_is_the_mean_period_inverted():
    # An uneven 100 Hz loop: periods of 5 ms and 15 ms in turn. The mean of 1/dt would say
    # 133 Hz; the mean period is 10 ms, so the shown rate stays near 100 Hz.
    ema = None
    for k in range(400):
        ema = loop_period(ema, 0.005 if k % 2 else 0.015)
    assert 1.0 / ema == pytest.approx(100.0, rel=0.05)


def test_loop_period_starts_at_the_first_period():
    assert loop_period(None, 0.02) == pytest.approx(0.02)
    assert loop_period(None, 0.0) > 0  # never zero, so 1 / period is defined
