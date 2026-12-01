"""SnapPlayer 도메인별 FastAPI 라우터 모음."""

from api.routers.audio import router as audio_router
from api.routers.jobs import router as jobs_router
from api.routers.lexicon import router as lexicon_router
from api.routers.media import router as media_router
from api.routers.player import router as player_router
from api.routers.summary_vocab import router as summary_vocab_router
from api.routers.system import router as system_router
from api.routers.tts import router as tts_router
from api.routers.youtube_account import router as youtube_account_router

ALL_ROUTERS = (
    system_router,
    media_router,
    youtube_account_router,
    jobs_router,
    player_router,
    summary_vocab_router,
    lexicon_router,
    tts_router,
    audio_router,
)

__all__ = [
    "ALL_ROUTERS",
    "audio_router",
    "jobs_router",
    "lexicon_router",
    "media_router",
    "player_router",
    "summary_vocab_router",
    "system_router",
    "tts_router",
]
