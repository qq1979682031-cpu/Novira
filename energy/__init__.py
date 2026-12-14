"""精力包：对外只暴露 model 的几个入口。"""

from .model import (  # noqa: F401
    config,
    curve_of,
    SCHEDULE_PRESETS,
    apply_schedule,
    boost,
    build_curve,
    schedule_of,
    set_curve,
    write,
    HOURLY_TARGET,
    MODE_LABEL,
    consume,
    curve_points,
    describe,
    hint_text,
    mode_of,
    read,
    step,
    target_at,
)
