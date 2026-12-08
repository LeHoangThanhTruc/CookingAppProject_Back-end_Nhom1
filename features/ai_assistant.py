
import os
import time
import logging

from collections import deque
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from security import get_current_user_id
from services.ai_service import process_ai_chat


router = APIRouter()

logger = logging.getLogger(__name__)


# ==========================================
# 1. REQUEST MODELS
# ==========================================

class ChatMessage(BaseModel):

    role: Literal["user", "assistant"]

    content: str = Field(
        min_length=1,
        max_length=3000
    )


class AiChatRequest(BaseModel):

    message: str = Field(
        min_length=1,
        max_length=2000
    )

    history: list[ChatMessage] = Field(
        default_factory=list,
        max_length=20
    )


# ==========================================
# 2. RATE LIMIT
# ==========================================

request_history = {}

active_users = set()

rate_limit_lock = Lock()


def acquire_request(user_id: int):

    now = time.monotonic()

    limit = max(1, min(
        int(os.getenv(
            "AI_MAX_REQUESTS_PER_MINUTE",
            "5"
        )),
        60
    ))

    with rate_limit_lock:

        # Xóa các bản ghi giới hạn đã hết hạn
        expired_users = []

        for uid, timestamps in request_history.items():

            while timestamps and now - timestamps[0] >= 60:
                timestamps.popleft()

            if not timestamps and uid not in active_users:
                expired_users.append(uid)

        for uid in expired_users:
            request_history.pop(uid, None)

        if user_id in active_users:
            raise HTTPException(
                status_code=429,
                detail="Panda AI đang xử lý câu hỏi trước đó."
            )

        timestamps = request_history.setdefault(
            user_id,
            deque()
        )

        if len(timestamps) >= limit:
            raise HTTPException(
                status_code=429,
                detail=(
                    "Bạn đã gửi quá nhiều câu hỏi. "
                    "Vui lòng thử lại sau."
                )
            )

        timestamps.append(now)

        active_users.add(user_id)


def release_request(user_id: int):

    with rate_limit_lock:
        active_users.discard(user_id)


# ==========================================
# 3. PANDA AI CHAT ENDPOINT
# ==========================================

@router.post("/chat")
def chat_with_panda(
    request: AiChatRequest,
    user_id: int = Depends(get_current_user_id)
):

    message = request.message.strip()

    if not message:
        raise HTTPException(
            status_code=400,
            detail="Vui lòng nhập câu hỏi."
        )

    acquire_request(user_id)

    try:

        history = [
            item.model_dump()
            for item in request.history
        ]

        return process_ai_chat(
            user_id=user_id,
            message=message,
            history=history
        )

    except HTTPException:
        raise

    except Exception as error:

        # Không ghi API Key, prompt hoặc dữ liệu
        # công thức riêng tư vào log.
        logger.error(
            "Panda AI error: %s",
            type(error).__name__
        )

        error_code = getattr(error, "code", None)

        if error_code == 429:
            raise HTTPException(
                status_code=429,
                detail=(
                    "Panda AI đang đạt giới hạn sử dụng. "
                    "Vui lòng thử lại sau."
                )
            )

        raise HTTPException(
            status_code=503,
            detail=(
                "Panda AI hiện không thể trả lời. "
                "Bạn vui lòng thử lại sau."
            )
        )

    finally:
        release_request(user_id)
