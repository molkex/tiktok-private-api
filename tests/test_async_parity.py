"""AST parity test verifying 100% sync/async method coverage across all 13 API modules."""
from __future__ import annotations

import ast
import pathlib
import unittest


def _public_methods(path: pathlib.Path, cls_name: str, *, async_only: bool = False) -> set[str]:
    tree = ast.parse(path.read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls_name:
            out: set[str] = set()
            for item in node.body:
                if async_only:
                    if isinstance(item, ast.AsyncFunctionDef) and not item.name.startswith("_"):
                        out.add(item.name)
                else:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith("_"):
                        out.add(item.name)
            return out
    raise AssertionError(f"Class {cls_name} not found in {path}")


class TestAsyncParity(unittest.TestCase):
    def test_all_sync_api_methods_have_async_counterparts(self) -> None:
        api_dir = pathlib.Path(__file__).resolve().parent.parent / "tiktokflow" / "api"
        async_path = api_dir / "async_endpoints.py"

        pairs = [
            ("feed.py", "FeedAPI", "AsyncFeedAPI"),
            ("user.py", "UserAPI", "AsyncUserAPI"),
            ("video.py", "VideoAPI", "AsyncVideoAPI"),
            ("upload.py", "UploadAPI", "AsyncUploadAPI"),
            ("search.py", "SearchAPI", "AsyncSearchAPI"),
            ("comment.py", "CommentAPI", "AsyncCommentAPI"),
            ("social.py", "SocialAPI", "AsyncSocialAPI"),
            ("music.py", "MusicAPI", "AsyncMusicAPI"),
            ("notice.py", "NoticeAPI", "AsyncNoticeAPI"),
            ("passport.py", "PassportAPI", "AsyncPassportAPI"),
            ("live.py", "LiveAPI", "AsyncLiveAPI"),
            ("dm.py", "DMAPI", "AsyncDMAPI"),
            ("effect.py", "EffectAPI", "AsyncEffectAPI"),
        ]
        for filename, sync_cls, async_cls in pairs:
            sync_methods = _public_methods(api_dir / filename, sync_cls)
            async_methods = _public_methods(async_path, async_cls, async_only=True)
            missing = sorted(sync_methods - async_methods)
            self.assertEqual(
                missing, [],
                f"{async_cls} missing async methods from {sync_cls}: {missing}",
            )


if __name__ == "__main__":
    unittest.main()
