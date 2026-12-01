"""Fictional offline specimen data shared by administrator tests and previews."""
from dataclasses import replace
from datetime import timedelta

from .models import History, Meta, Reset, ScheduledReset, Source, Stats, Status, Watch

def _source(kind):
    return Source("agy_pulse_demo", f"https://example.com/agy-pulse-demo/{kind}")


def sample_data(now):
    reset = Reset(
        "100", now - timedelta(days=2), "weekly", ("gemini", "argon"), ("all",),
        "model_launch", "Gemini pool capacity was expanded.", "This announcement is sample copy.",
        "Sample announcement: Gemini and Argon quotas have been reset for everyone.\n\n"
        "Thanks for trying the new model lineup!", _source("reset"), (),
    )
    scheduled = ScheduledReset(
        "101", "scheduled", now - timedelta(hours=4),
        "Sample promise: we’ll reset the Gemini pool after the next rollout completes.", _source("scheduled"),
    )
    watch = Watch(
        "strong", "model_launch", now - timedelta(hours=1), now + timedelta(hours=7),
        "示例规则：模型上线，同时出现团队额度调整信号。",
        "示例轨迹：最近几次上线中，团队曾在观察窗口内宣布额度重置。",
        "Sample signal: the team is monitoring load after the model launch.", _source("watch"),
    )
    meta = Meta(now)
    status = Status(reset, scheduled, watch, Stats(18, reset.announced_at, 2, 11.4, 7, 44), meta)
    older = replace(
        reset, id="90", announced_at=now - timedelta(days=9), kind="rate_limit",
        models=("gemini",), plans=("paid",), trigger="incident", limit_change=None, note=None,
        text="Sample announcement: the Gemini pool was reset after the service recovered.",
    )
    previous = replace(
        older, id="80", announced_at=now - timedelta(days=20), trigger="product_release",
        text="Sample announcement: Gemini quotas were reset during the rollout.",
    )
    return status, History((reset, older, previous), False, None, meta)
