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
from .direct_post_oauth import (
    AsyncDirectPostQueue,
    DirectPostQueue,
    OAuthAccount,
    OAuthTokenStore,
    OAuthTokens,
    PublishJob,
    PublishOutcome,
    PublishResult,
    ResolvedCredentials,
    StatusPoll,
    async_poll_publish_status,
    async_publish_and_confirm,
    async_publish_video_with_retry,
    async_refresh_oauth_token,
    mask_token,
    poll_publish_status,
    publish_and_confirm,
    publish_video_with_retry,
    refresh_oauth_token,
    resolve_direct_post_credentials,
    resolve_direct_post_token,
)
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
    probe_account_suspension,
    register_email_account,
    register_email_account_48,
    register_phone_account_48,
)
from .search import SearchAPI
from .shop import AsyncShopAPI, ShopAPI
from .social import SocialAPI
from .upload import (
    CREATE_PHOTO,
    LIVE_PHOTO_ORIGINAL_SHOOT,
    LIVE_PHOTO_ORIGINAL_UPLOAD,
    LIVE_PHOTO_TYPE_LIVE,
    LIVE_PHOTO_TYPE_LOOP,
    LIVE_PHOTO_TYPE_STATIC,
    LivePhotoSlide,
    UploadAPI,
    build_video_tracking_events,
    inspect_live_photo_aweme,
    parse_pvt_bundle,
    verify_live_photo_slide,
)
from .writes import WriteResult, sticky_write, sticky_write_async
from .user import UserAPI
from .video import VideoAPI

__all__ = [
    "FeedAPI",
    "UserAPI",
    "VideoAPI",
    "UploadAPI",
    "CREATE_PHOTO",
    "LivePhotoSlide",
    "build_video_tracking_events",
    "LIVE_PHOTO_TYPE_STATIC",
    "LIVE_PHOTO_TYPE_LIVE",
    "LIVE_PHOTO_TYPE_LOOP",
    "LIVE_PHOTO_ORIGINAL_UPLOAD",
    "LIVE_PHOTO_ORIGINAL_SHOOT",
    "parse_pvt_bundle",
    "inspect_live_photo_aweme",
    "verify_live_photo_slide",
    "DirectPostAPI",
    "AsyncDirectPostAPI",
    "VideoPost",
    "PostStatus",
    "VideoTransferError",
    "OAuthTokens",
    "OAuthAccount",
    "OAuthTokenStore",
    "ResolvedCredentials",
    "refresh_oauth_token",
    "async_refresh_oauth_token",
    "resolve_direct_post_credentials",
    "resolve_direct_post_token",
    "mask_token",
    "PublishResult",
    "StatusPoll",
    "PublishOutcome",
    "PublishJob",
    "publish_video_with_retry",
    "async_publish_video_with_retry",
    "poll_publish_status",
    "async_poll_publish_status",
    "publish_and_confirm",
    "async_publish_and_confirm",
    "DirectPostQueue",
    "AsyncDirectPostQueue",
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
