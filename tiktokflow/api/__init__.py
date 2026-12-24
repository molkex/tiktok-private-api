"""Shared mobile API endpoint modules (transport-agnostic for Android & iOS)."""
from __future__ import annotations

from .async_endpoints import (
    AsyncCommentAPI,
    AsyncDMAPI,
    AsyncEffectAPI,
    AsyncFeedAPI,
    AsyncLiveAPI,
    AsyncMusicAPI,
    AsyncNoticeAPI,
    AsyncPassportAPI,
    AsyncSearchAPI,
    AsyncSocialAPI,
    AsyncUploadAPI,
    AsyncUserAPI,
    AsyncVideoAPI,
)
from .comment import CommentAPI
from .direct_post import AsyncDirectPostAPI, DirectPostAPI, PostStatus, VideoPost, VideoTransferError
from .dm import DMAPI
from .effect import EffectAPI
from .feed import FeedAPI
from .live import LiveAPI
from .mssdk import AsyncMSSDKAPI, MSSDKAPI
from .music import MusicAPI
from .notice import NoticeAPI
from .enrollment import AsyncEnrollment, Enrollment, EnrollmentReport
from .passport import PassportAPI
from .registration import (
    RegistrationResult,
    register_email_account,
    register_email_account_48,
)
from .search import SearchAPI
from .shop import AsyncShopAPI, ShopAPI
from .social import SocialAPI
from .upload import UploadAPI
from .writes import WriteResult, sticky_write, sticky_write_async
from .user import UserAPI
from .video import VideoAPI

__all__ = [
    "FeedAPI",
    "UserAPI",
    "VideoAPI",
    "UploadAPI",
    "DirectPostAPI",
    "AsyncDirectPostAPI",
    "VideoPost",
    "PostStatus",
    "VideoTransferError",
    "SearchAPI",
    "ShopAPI",
    "CommentAPI",
    "SocialAPI",
    "MusicAPI",
    "NoticeAPI",
    "PassportAPI",
    "MSSDKAPI",
    "LiveAPI",
    "DMAPI",
    "EffectAPI",
    "AsyncFeedAPI",
    "AsyncUserAPI",
    "AsyncVideoAPI",
    "AsyncUploadAPI",
    "AsyncSearchAPI",
    "AsyncShopAPI",
    "AsyncCommentAPI",
    "AsyncSocialAPI",
    "AsyncMusicAPI",
    "AsyncNoticeAPI",
    "AsyncPassportAPI",
    "AsyncMSSDKAPI",
    "AsyncLiveAPI",
    "AsyncDMAPI",
    "AsyncEffectAPI",
    "AsyncEnrollment",
    "Enrollment",
    "EnrollmentReport",
    "WriteResult",
    "sticky_write",
    "sticky_write_async",
]
