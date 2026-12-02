"""Input selection policy shared by session and portable subtitle identities."""
from __future__ import annotations

from core.domain.models import LivePlayerOptions, PipelineOptions


def build_subtitle_input_profile(options: LivePlayerOptions | PipelineOptions) -> dict[str, bool]:
    profile = {
        "prefer_existing_subtitles": bool(options.prefer_existing_subtitles),
        "prefer_hardsub_ocr": bool(options.prefer_hardsub_ocr),
    }
    if bool(getattr(options, "prefer_target_subtitle", False)):
        profile["prefer_target_subtitle"] = True
    return profile
