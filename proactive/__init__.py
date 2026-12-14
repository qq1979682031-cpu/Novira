"""Public interfaces for contact scoring, state tracking and simulation."""

from .config import load_config, save_default_config
from .scorer import SCORE_THRESHOLD, in_spec, score
from .sender import ShadowSender
from .state import ShadowState

__all__ = [
    "SCORE_THRESHOLD",
    "in_spec",
    "score",
    "load_config",
    "save_default_config",
    "ShadowState",
    "ShadowSender",
]
