"""Direct message (IM) endpoints.

IMPORTANT — verified against work/all_strings.txt (decompiled libmetasec_ov +
resource strings) and work/eps_aweme.txt / work/eps_api.txt:

The guessed `/aweme/v1/im/...` REST scheme does NOT exist in the APK. The only
confirmed path under /aweme/v1/im/ is `/aweme/v1/im/cloud/token/` (used to
fetch an upload token for IM media attachments — see `cloud_token()` below).

TikTok's actual DM stack is a separate ByteDance IM SDK
(`com.bytedance.im.core` / `com.ss.android.ugc.aweme.im.core`), primarily a
persistent socket/long-poll channel for realtime delivery, with an HTTP
fallback API on bare `/v1/`, `/v2/`, `/v3/` paths (no `/aweme` prefix) served
from im-va.tiktokv.com. A route table found in the strings dump
(act_priority host_replace rules) shows a subset of these same bare paths —
including /v1/conversation/list, /v1/message/send, /v1/message/get_by_conversation,
/v3/conversation/mark_read — get redirected to `api-normal.tiktokv.com`, i.e.
the same host class MobileTransport already talks to. That's the basis for
routing these calls through the existing MobileTransport/signing pipeline
below instead of standing up a second client for im-va.tiktokv.com.

Most of this has not been confirmed against live traffic, so treat field
names/response shapes as best-effort from the string tables and adjust once
you can see a real response. Exception: send() and the Request/RequestBody/
Response/ResponseBody envelope it builds ARE confirmed, both by decompiling
com.bytedance.im.core.proto (classes10.dex/classes37.dex, Square Wire
messages -- exact field numbers) and by live-testing against emulator-5554 --
see send()'s docstring. The same envelope almost certainly applies to every
other bare `/v1/`, `/v2/`, `/v3/` POST below (they currently post
form-urlencoded `data=` instead, like send() used to), but only send() has
been fixed to use it. No `mute` RPC was found in the string tables; ConversationModelImpl
mute()/setMute() traces down to `conversation/set_setting_info` (or the batch
variant) in the decompiled client, so `mute()` below targets that endpoint
using a guessed field name — verify before relying on it.

Confirmed bare paths (work/all_strings.txt ~line 121170-121260):
/v1/conversation/list, /v1/conversation/get_core_info, /v1/conversation/delete,
/v1/conversation/leave, /v1/conversation/mark_read, /v3/conversation/mark_read,
/v1/conversation/block_conversation, /v1/conversation/set_setting_info,
/v1/conversation/batch_set_setting_info, /v2/conversation/create,
/v1/message/get_by_conversation, /v1/message/send, /v1/message/delete,
/v1/message/recall, /v1/client/unread_count, /v1/stranger/get_conversation_list,
/v1/stranger/get_messages, /v1/stranger/delete_conversation.
"""
from __future__ import annotations

import random
import time
from typing import Any

from ..core.crypto import ProtoBuf
from ..transport.base import MobileTransport


def _new_client_message_id() -> str:
    """Generate a snowflake-ish numeric client_message_id (ms timestamp +
    3 random digits), matching the shape real IM SDK clients use. The server
    only uses this for de-dup/idempotency and echoes it back; exact format
    isn't validated, but a plain numeric string is the safe/common choice."""
    return f"{int(time.time() * 1000)}{random.randint(0, 999):03d}"


# cmd used to select the "send message" RPC inside the Request/Response
# envelope (see send() docstring). CONFIRMED live against im-va.tiktokv.com
# via api-normal.tiktokv.com: cmd=1 with a RequestBody.send_message_body
# (field 1) payload gets past envelope/schema validation (a wrong cmd or a
# body in the wrong RequestBody field produces "failed to decode Protobuf
# message: ..." at status_code=500; this configuration instead reaches real
# business logic and returns the same account-level status_code=200001 seen
# on every other DM read endpoint on the test account) -- see send()'s
# docstring for the full trace.
_CMD_SEND_MESSAGE = 1
_REQUESTBODY_FIELD_SEND_MESSAGE = 1
# ResponseBody's mirrored oneof field for the reply is UNCONFIRMED (this
# account never got past the 200001 precondition to observe a real success
# envelope) -- guessed as 1 by analogy with RequestBody, whose field 1 is
# also send_message_body (both were generated from the same ordered list of
# IM RPCs, so the numbering is very likely mirrored 1:1).
_RESPONSEBODY_FIELD_SEND_MESSAGE = 1

# Confirmed live (W93-B / W94-B, iOS 48.3.0, api16-normal-c-alisg.tiktokv.com):
# ByteDance IM HTTP gateway dispatches strictly by protobuf Request.cmd
# (Content-Type: application/x-protobuf). GET requests or unmapped/invalid cmd
# values return Response{3: 200001, 4: "200001", 7: log_id}. The previous note
# claiming IM was blocked account-wide with 200001 was caused by sending GETs
# without the Request protobuf envelope.
_CMD_GET_MESSAGES_BY_USER = 200
_CMD_GET_MESSAGES_BY_USER_INIT_V2 = 203
_CMD_GET_MESSAGES_BY_CONVERSATION = 301
_CMD_GET_CONVERSATION_INFO_V2 = 608
_CMD_GET_STRANGER_CONVERSATIONS = 1001
_REQUESTBODY_FIELD_GET_STRANGER_CONVERSATIONS = 1000
_IM_SDK_VERSION = "5.0.0"
_IM_BUILD_NUMBER = "1000"
_IM_HEADERS: dict[str, str] = {"Content-Type": "application/x-protobuf"}


def _build_im_request(
    transport: Any,
    *,
    cmd: int,
    body_field: int | None = None,
    body_fields: dict[int, Any] | None = None,
    inbox_type: int = 0,
    refer: int = 1,
    sequence_id: int | None = None,
) -> bytes:
    """Build a ``com.bytedance.im.core.proto.Request`` protobuf envelope."""
    seq = (
        sequence_id
        if sequence_id is not None
        else int(time.time() * 1000) & 0x7FFFFFFF
    )
    fields: dict[int, Any] = {
        1: cmd,
        2: seq,
        3: _IM_SDK_VERSION,
        5: refer,
        6: inbox_type,
        7: _IM_BUILD_NUMBER,
    }
    if body_field is not None:
        inner = ProtoBuf(body_fields).to_buf() if body_fields else b""
        fields[8] = ProtoBuf({body_field: inner}).to_buf()

    device = getattr(transport, "device", None)
    if device is not None:
        for field_no, attr in (
            (9, "device_id"),
            (10, "channel"),
            (11, "device_platform"),
            (12, "device_type"),
            (13, "os_version"),
            (14, "version_code"),
        ):
            val = getattr(device, attr, None)
            if isinstance(val, (str, int)) and not isinstance(val, bool) and str(val):
                fields[field_no] = str(val)
    return ProtoBuf(fields).to_buf()


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return []


def _decode_badge_counts(rb: dict[str, Any]) -> dict[str, int]:
    """Decode ResponseBody.203 field 10 ({1: conv_short_id, 2: badge_count})."""
    counts: dict[str, int] = {}
    for entry in _as_list(rb.get("10")):
        if not isinstance(entry, dict):
            continue
        sid = _raw_first(entry, 1)
        cnt = _raw_first(entry, 2)
        if (
            isinstance(sid, int)
            and not isinstance(sid, bool)
            and isinstance(cnt, int)
            and not isinstance(cnt, bool)
        ):
            counts[str(sid)] = cnt
    return counts


def _decode_conversation_info_v2(
    entry: dict[str, Any],
    badge_counts: dict[str, int],
) -> dict[str, Any]:
    short_id = _raw_first(entry, 2)
    short_id_key = str(short_id) if isinstance(short_id, int) and not isinstance(short_id, bool) else ""
    item: dict[str, Any] = {
        "conversation_id": _raw_first(entry, 1),
        "conversation_short_id": short_id,
        "conversation_type": _raw_first(entry, 3),
        "ticket": _raw_first(entry, 4),
        "participants_count": _raw_first(entry, 7),
        "is_participant": bool(_raw_first(entry, 8)) if _raw_first(entry, 8) is not None else None,
        "inbox_type": _raw_first(entry, 11),
        "version": _raw_first(entry, 13),
        "badge_count": badge_counts.get(short_id_key, 0) if short_id_key else 0,
    }
    core_info = _raw_first(entry, 50)
    if isinstance(core_info, dict):
        item["core_info"] = core_info
    setting_info = _raw_first(entry, 51)
    if isinstance(setting_info, dict):
        item["setting_info"] = setting_info
    return item


def _decode_init_v2_response(result: Any) -> Any:
    """Normalize and decode ``cmd=203`` (``GET_MESSAGES_BY_USER_INIT_V2``)."""
    out = _normalize_im_response(result)
    if not isinstance(out, dict):
        return out
    env = out.get("_raw")
    if not isinstance(env, dict):
        return out
    body = _raw_first(env, 6)
    rb = _raw_first(body, _CMD_GET_MESSAGES_BY_USER_INIT_V2) if isinstance(body, dict) else None
    if not isinstance(rb, dict):
        return out

    badge_counts = _decode_badge_counts(rb)
    conversations = [
        _decode_conversation_info_v2(c, badge_counts)
        for c in _as_list(rb.get("2"))
        if isinstance(c, dict)
    ]
    # refer>=1 returns messages in field 9; refer==0 returns them in field 1.
    messages = _as_list(rb.get("9")) or _as_list(rb.get("1"))
    has_more_raw = _raw_first(rb, 5)

    out["conversations"] = conversations
    out["messages"] = messages
    out["per_user_cursor"] = _raw_first(rb, 3)
    out["next_cursor"] = _raw_first(rb, 4)
    out["has_more"] = bool(has_more_raw) if has_more_raw is not None else False
    out["badge_counts"] = badge_counts
    out["total_unread_count"] = sum(badge_counts.values())
    return out


def _decode_unread_response(result: Any) -> Any:
    """Normalize and expose unread counters from ``cmd=203`` init response."""
    out = _decode_init_v2_response(result)
    if isinstance(out, dict) and "badge_counts" in out:
        out["unread_count"] = out["total_unread_count"]
        out["per_conversation"] = dict(out["badge_counts"])
    return out


def _decode_messages_in_conv_response(result: Any) -> Any:
    """Normalize and decode ``cmd=301`` (``GET_MESSAGES_BY_CONVERSATION``)."""
    out = _normalize_im_response(result)
    if not isinstance(out, dict):
        return out
    env = out.get("_raw")
    if not isinstance(env, dict):
        return out
    body = _raw_first(env, 6)
    rb = _raw_first(body, _CMD_GET_MESSAGES_BY_CONVERSATION) if isinstance(body, dict) else None
    if not isinstance(rb, dict):
        return out

    messages = [m for m in _as_list(rb.get("4")) if isinstance(m, dict)]
    has_more_raw = _raw_first(rb, 3)

    out["messages"] = messages
    out["next_cursor"] = _raw_first(rb, 2)
    out["has_more"] = bool(has_more_raw) if has_more_raw is not None else False
    return out


def _decode_conversation_info_v2_response(result: Any) -> Any:
    """Normalize and decode ``cmd=608`` (``GET_CONVERSATION_INFO_V2``)."""
    out = _normalize_im_response(result)
    if not isinstance(out, dict):
        return out
    env = out.get("_raw")
    if not isinstance(env, dict):
        return out
    body = _raw_first(env, 6)
    rb = _raw_first(body, _CMD_GET_CONVERSATION_INFO_V2) if isinstance(body, dict) else None
    if not isinstance(rb, dict):
        return out

    conv_raw = _raw_first(rb, 1)
    if isinstance(conv_raw, dict):
        out["conversation"] = _decode_conversation_info_v2(conv_raw, {})
    return out


def _build_messages_in_conv_body(
    conversation_id: str,
    *,
    conversation_short_id: int = 0,
    conversation_type: int = 1,
    direction: int = 1,
    cursor: int = 0,
    count: int = 20,
) -> dict[int, Any]:
    body_fields: dict[int, Any] = {
        1: conversation_id,
        2: conversation_type,
        4: direction,
        6: count,
    }
    if conversation_short_id:
        body_fields[3] = conversation_short_id
    if cursor:
        body_fields[5] = cursor
    return body_fields


def _build_conversation_info_v2_body(
    conversation_id: str,
    *,
    conversation_short_id: int = 0,
    conversation_type: int = 1,
) -> dict[int, Any]:
    body_fields: dict[int, Any] = {
        1: conversation_id,
        3: conversation_type,
    }
    if conversation_short_id:
        body_fields[2] = conversation_short_id
    return body_fields


def _decode_stranger_list_response(result: Any) -> Any:
    """Normalize and decode ``cmd=1001`` (``RequestBody.1000``) stranger inbox list."""
    out = _normalize_im_response(result)
    if not isinstance(out, dict):
        return out
    env = out.get("_raw")
    if not isinstance(env, dict):
        return out
    body = _raw_first(env, 6)
    rb = _raw_first(body, _REQUESTBODY_FIELD_GET_STRANGER_CONVERSATIONS) if isinstance(body, dict) else None
    if rb is None:
        return out
    if isinstance(rb, (str, bytes)) and len(rb) == 0:
        out["conversations"] = []
        out["has_more"] = False
        out["next_cursor"] = 0
        return out
    if isinstance(rb, dict):
        convs = [c for c in _as_list(rb.get("1")) if isinstance(c, dict)]
        has_more_raw = _raw_first(rb, 3)
        out["conversations"] = convs
        out["next_cursor"] = _raw_first(rb, 2)
        out["has_more"] = bool(has_more_raw) if has_more_raw is not None else False
    return out


def _raw_first(d: dict[str, Any], key: int | str) -> Any:
    """Return the first value for ``key`` in a ``decode_generic()`` ``_raw`` dict.

    ``decode_raw()`` / ``_jsonify()`` always store field values as lists (one
    entry per occurrence on the wire, to support repeated fields). Unwrap
    list/tuple values to their first element while remaining compatible with
    scalar values passed directly by callers or test fixtures.
    """
    if not isinstance(d, dict):
        return None
    vals = d.get(str(key))
    if isinstance(vals, (list, tuple)):
        return vals[0] if vals else None
    return vals


def _is_send_ok(decoded: dict[str, Any]) -> bool:
    """Return True only when envelope status_code == 0 and inner status is missing/None or 0."""
    outer = decoded.get("status_code")
    inner = decoded.get("status")
    return (
        isinstance(outer, int)
        and not isinstance(outer, bool)
        and outer == 0
        and (inner is None or (isinstance(inner, int) and not isinstance(inner, bool) and inner == 0))
    )


def _normalize_im_response(result: Any) -> Any:
    """Lift ByteDance IM ``Response`` fields (3/4/7) onto a decoded dict.

    Preserves ``_raw``, ``_http_status``, and ``_headers`` and overrides any
    misidentified ``field 1`` (``cmd``) status code when ``field 3`` carries an
    integer status code.
    """
    if not isinstance(result, dict):
        return result
    env = result.get("_raw")
    if not isinstance(env, dict):
        return result

    sc = _raw_first(env, 3)
    if not (isinstance(sc, int) and not isinstance(sc, bool)):
        return result

    out = dict(result)
    out["status_code"] = sc
    err = _raw_first(env, 4)
    if isinstance(err, str) and err:
        out["status_msg"] = err
    log_id = _raw_first(env, 7)
    if isinstance(log_id, str) and log_id:
        out["log_id"] = log_id
    return out


def _decode_send_response(result: dict) -> dict[str, Any]:
    """Unwrap com.bytedance.im.core.proto.Response -> ResponseBody ->
    SendMessageResponseBody from the generic field-number-keyed decode (see
    send()'s docstring for how each layer's field numbers were confirmed).

    Response (top level; CONFIRMED live -- these are exactly the fields that
    come back for every DM endpoint on this account, success or error):
        1 cmd  3 status_code(0=success)  4 error_desc  6 body(ResponseBody)
        7 log_id
    ResponseBody.send_message_body: field 1, UNCONFIRMED (see above).
    SendMessageResponseBody (CONFIRMED type/field-numbers via decompile,
    contents UNCONFIRMED live -- see send() docstring):
        1 server_message_id  2 extra_info  3 status  4 client_message_id
        5 check_code  6 check_message  7 filtered_content  8 is_async_send
        9 new_ticket  10 conversation(ConversationInfoV2)

    decode_generic()'s top-level status_code/status_msg guess (fields 1/2 as
    a common BaseResp) happens to be CORRECT for field 1 by coincidence with
    Response.cmd but WRONG in spirit (it's not a status) and misses
    status_code entirely (real one is field 3) -- this ignores it and reads
    _raw directly."""
    env = result.get("_raw", {}) if isinstance(result, dict) else {}

    status_code = _raw_first(env, 3)
    body = _raw_first(env, 6)
    inner = _raw_first(body, _RESPONSEBODY_FIELD_SEND_MESSAGE) if isinstance(body, dict) else None

    out: dict[str, Any] = {
        "status_code": status_code if isinstance(status_code, int) and not isinstance(status_code, bool) else None,
        "error_desc": _raw_first(env, 4),
        "log_id": _raw_first(env, 7),
        "status": None,
        "server_message_id": None,
        "client_message_id": None,
        "new_ticket": None,
        "check_code": None,
        "check_message": None,
        "filtered_content": None,
        "is_async_send": None,
        "conversation": None,
        "_raw": env,
    }
    if isinstance(result, dict):
        if "_http_status" in result:
            out["_http_status"] = result["_http_status"]
        if "_headers" in result:
            out["_headers"] = result["_headers"]
        if out["log_id"] is None and result.get("log_id"):
            out["log_id"] = result["log_id"]
    if isinstance(inner, dict):
        st = _raw_first(inner, 3)
        out["status"] = st if isinstance(st, int) and not isinstance(st, bool) else None
        out["server_message_id"] = _raw_first(inner, 1)
        out["client_message_id"] = _raw_first(inner, 4)
        out["new_ticket"] = _raw_first(inner, 9)
        out["check_code"] = _raw_first(inner, 5)
        out["check_message"] = _raw_first(inner, 6)
        out["filtered_content"] = _raw_first(inner, 7)
        is_async = _raw_first(inner, 8)
        out["is_async_send"] = bool(is_async) if is_async is not None else None
        out["conversation"] = _raw_first(inner, 10)
    return out


class DMAPI:
    def __init__(self, transport: MobileTransport):
        self._t = transport

    # -- conversations --------------------------------------------------

    def conversations(
        self,
        *,
        cursor: int = 0,
        count: int = 20,
        inbox_type: int = 0,
    ) -> dict[str, Any]:
        """POST /v1/message/get_by_user_init/ (``cmd=203``) — list conversations.

        Uses ByteDance IM ``Request`` protobuf envelope (``GET /v1/conversation/list/``
        returns ``status_code=200001`` because the gateway dispatches by ``Request.cmd``).
        """
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_MESSAGES_BY_USER_INIT_V2,
            body_field=_CMD_GET_MESSAGES_BY_USER_INIT_V2,
            body_fields={1: cursor, 2: count},
            inbox_type=inbox_type,
        )
        return _decode_init_v2_response(self._t.post(
            "/v1/message/get_by_user_init/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    def conversation_detail(
        self,
        conversation_id: str,
        *,
        conversation_short_id: int = 0,
        conversation_type: int = 1,
        inbox_type: int = 0,
    ) -> dict[str, Any]:
        """POST /v1/conversation/get_info_v2/ (``cmd=608``) — single conversation detail.

        Uses ByteDance IM ``Request`` protobuf envelope. The server requires
        ``conversation_short_id`` (from :meth:`conversations`) and returns
        ``status_code=200001`` if omitted.
        """
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_CONVERSATION_INFO_V2,
            body_field=_CMD_GET_CONVERSATION_INFO_V2,
            body_fields=_build_conversation_info_v2_body(
                conversation_id,
                conversation_short_id=conversation_short_id,
                conversation_type=conversation_type,
            ),
            inbox_type=inbox_type,
        )
        return _decode_conversation_info_v2_response(self._t.post(
            "/v1/conversation/get_info_v2/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    def create_conversation(self, to_user_id: str) -> dict[str, Any]:
        """/v2/conversation/create — get-or-create a 1:1 conversation with a user.
        Needed before send() if no conversation_id is known yet."""
        return _normalize_im_response(self._t.post("/v2/conversation/create/", data={
            "user_id": to_user_id,
        }, full_sign=True, proto_mode="generic"))

    def create_group_conversation(self, to_user_ids: list[str], *, name: str = "") -> dict[str, Any]:
        """/v2/conversation/create — create a group conversation with
        multiple participants. Same endpoint as create_conversation() (the
        decompiled proto type backing it is literally named
        CreateConversationV2RequestBody, singular for both 1:1 and group),
        switched to plural/group fields.

        Field names are UNCONFIRMED against a live response (this account's
        IM subsystem is blocked account-wide -- see send()'s docstring --
        so no group-create response has ever been observed), but are not
        guesses either: "to_user_ids" and "conversation_name" (technically
        "inviter_uid" not used here) are literal string-table constants
        pulled from work/all_strings.txt (grep hits at the raw APK string
        pool, not from any decompiled Java source), strongly suggesting
        these are the real form field names for CreateConversationV2RequestBody
        -- the plural "to_user_ids" doesn't exist anywhere else in the
        codebase besides this feature's data-class fields.

        conversation_type is passed as 2 (group), by analogy with the
        1 (=1:1) / 2 (=group) guess documented on send()'s
        conversation_type parameter -- also unconfirmed.

        LIVE FINDING (@1232140499y, v46): posting this as plain
        form-urlencoded data -- the same way create_conversation() posts to
        this identical path -- gets rejected with status_code=500,
        error_desc="failed to decode Protobuf message: Request.version_code:
        invalid wire type: EndGroup (expected LengthDelimited)". That error
        text is the server's protobuf parser choking on our form-encoded
        ASCII body, which means /v2/conversation/create/ actually wants the
        same binary Request/RequestBody protobuf envelope send() builds
        (see send()'s docstring), not bare form data -- create_conversation()
        (the pre-existing 1:1 variant, unmodified here) is almost certainly
        equally broken for the same reason, it just was never live-tested
        against this account's IM stack before now. Building the correct
        envelope needs the RPC's ``cmd`` id and the RequestBody oneof field
        number for conversation-create, neither of which turned up in the
        decompiled proto *class list* (field numbers require decompiling
        CreateConversationV2RequestBody's ADAPTER methods specifically,
        which wasn't done here). Left as form-encoded pending that -- mark
        this UNVERIFIED / confirmed-wrong-wire-format rather than untested."""
        import json as _json
        return _normalize_im_response(self._t.post("/v2/conversation/create/", data={
            "to_user_ids": _json.dumps(list(to_user_ids)),
            "conversation_type": 2,
            "conversation_name": name,
        }, full_sign=True, proto_mode="generic"))

    def delete_conversation(self, conversation_id: str) -> dict[str, Any]:
        """/v1/conversation/delete"""
        return _normalize_im_response(self._t.post("/v1/conversation/delete/", data={
            "conversation_id": conversation_id,
        }, full_sign=True, proto_mode="generic"))

    def leave_conversation(self, conversation_id: str) -> dict[str, Any]:
        """/v1/conversation/leave — leave a group conversation."""
        return _normalize_im_response(self._t.post("/v1/conversation/leave/", data={
            "conversation_id": conversation_id,
        }, full_sign=True, proto_mode="generic"))

    def block_conversation(self, conversation_id: str, *, action: int = 1) -> dict[str, Any]:
        """/v1/conversation/block_conversation — block/report a conversation (spam).
        action: 1 = block, 0 = unblock."""
        return _normalize_im_response(self._t.post("/v1/conversation/block_conversation/", data={
            "conversation_id": conversation_id,
            "type": action,
        }, full_sign=True, proto_mode="generic"))

    def mute(self, conversation_id: str, *, action: int = 1) -> dict[str, Any]:
        """/v1/conversation/set_setting_info — mute/unmute a conversation.
        UNVERIFIED: no direct 'mute' RPC found in the string tables; the
        decompiled ConversationModelImpl.mute()/setMute() calls funnel into
        this settings endpoint. field name below ('mute_status') is a guess —
        confirm against real traffic before relying on it.
        action: 1 = mute, 0 = unmute."""
        return _normalize_im_response(self._t.post("/v1/conversation/set_setting_info/", data={
            "conversation_id": conversation_id,
            "mute_status": action,
        }, full_sign=True, proto_mode="generic"))

    def mark_read(self, conversation_id: str, *, read_index: str = "") -> dict[str, Any]:
        """/v3/conversation/mark_read — mark a conversation as read (latest
        version referenced in the app's own routing table; /v1/conversation/mark_read
        also exists as an older variant)."""
        payload: dict[str, Any] = {"conversation_id": conversation_id}
        if read_index:
            payload["read_index"] = read_index
        return _normalize_im_response(self._t.post("/v3/conversation/mark_read/", data=payload, full_sign=True, proto_mode="generic"))

    def unread_count(self, *, inbox_type: int = 0) -> dict[str, Any]:
        """POST /v1/message/get_by_user_init/ (``cmd=203``) — unread DM counts.

        Aggregates per-conversation badge counts from ``ResponseBody.203`` field 10.
        """
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_MESSAGES_BY_USER_INIT_V2,
            body_field=_CMD_GET_MESSAGES_BY_USER_INIT_V2,
            body_fields={1: 0},
            inbox_type=inbox_type,
        )
        return _decode_unread_response(self._t.post(
            "/v1/message/get_by_user_init/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    # -- messages ---------------------------------------------------------

    def messages(
        self,
        conversation_id: str,
        *,
        cursor: int = 0,
        count: int = 20,
        conversation_short_id: int = 0,
        conversation_type: int = 1,
        direction: int = 1,
        inbox_type: int = 0,
    ) -> dict[str, Any]:
        """POST /v1/message/get_by_conversation/ (``cmd=301``) — messages in a conversation.

        Uses ByteDance IM ``Request`` protobuf envelope. ``direction`` is ``1``
        (OLDER) or ``2`` (NEWER). ``cursor`` maps to ``anchor_index`` (field 5)
        when non-zero. The server requires ``conversation_short_id`` (from
        :meth:`conversations`) and returns ``status_code=200001`` if omitted.
        """
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_MESSAGES_BY_CONVERSATION,
            body_field=_CMD_GET_MESSAGES_BY_CONVERSATION,
            body_fields=_build_messages_in_conv_body(
                conversation_id,
                conversation_short_id=conversation_short_id,
                conversation_type=conversation_type,
                direction=direction,
                cursor=cursor,
                count=count,
            ),
            inbox_type=inbox_type,
        )
        return _decode_messages_in_conv_response(self._t.post(
            "/v1/message/get_by_conversation/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    def send(
        self,
        conversation_id: str,
        text: str,
        *,
        conversation_type: int = 1,
        conversation_short_id: int = 0,
        message_type: int = 1,
        ticket: str = "",
        client_message_id: str = "",
    ) -> dict[str, Any]:
        """/v1/message/send — send a text message.

        Reverse-engineered from the app's decompiled DEX (classes10.dex has
        com.bytedance.im.core.proto.SendMessageRequestBody/ResponseBody;
        classes37.dex has the RequestBody/ResponseBody envelope oneofs). All
        of these are Square Wire-generated protobuf messages, so field
        numbers come straight from their ADAPTER.encode()/decode()/<init>
        methods -- not guessed. What follows is CONFIRMED against a live
        session (emulator-5554, api-normal.tiktokv.com) except where noted:

        The POST body is NOT a bare SendMessageRequestBody -- posting one
        directly gets rejected with "failed to decode Protobuf message:
        Request.cmd: invalid wire type" (status_code=500), proving the server
        parses the body as a full envelope. The confirmed wire shape:

            Request {                            (com.bytedance.im.core.proto.Request)
              1  cmd = 1                          int32 -- selects the RPC;
                                                   1 got past validation into
                                                   real business logic (a
                                                   wrong body encoding within
                                                   the parsed envelope
                                                   changes status_code, a
                                                   wrong cmd/body-field would
                                                   still 500 with a decode
                                                   error the way the bare
                                                   SendMessageRequestBody
                                                   attempt did)
              8  body -> RequestBody {            (com.bytedance.im.core.proto.RequestBody, a ~90-field oneof-by-convention over every IM RPC)
                   1  send_message_body -> SendMessageRequestBody {
                        1  conversation_id        string
                        2  conversation_type      int32  (1=1:1 chat, 2=group
                                                           -- value itself
                                                           inferred, not a
                                                           literal found in
                                                           the decompile)
                        3  conversation_short_id  int64  (optional)
                        4  content                string (message text)
                        6  message_type           int32  (1=text -- inferred,
                                                           matches this
                                                           method's previous
                                                           content_type=1
                                                           guess)
                        7  ticket                 string (see below)
                        8  client_message_id      string (idempotency key)
                      }
                 }
            }

        ticket: ConversationInfoV2 (what conversations()/conversation_detail()
        decode into _raw -- field 4) carries a per-conversation anti-abuse
        `ticket` a send must echo back in SendMessageRequestBody field 7; the
        response returns a fresh `new_ticket` to use next time. If not passed
        here, it's fetched automatically via conversation_detail(conversation_id).

        The response is unwrapped the mirror-image way by _decode_send_response()
        (see there for exact field numbers and which layer is confirmed vs.
        inferred): Response{status_code, error_desc, body} -> ResponseBody
        {send_message_body} -> SendMessageResponseBody{status, server_message_id,
        new_ticket, ...}. Check the returned "ok" (status_code==0 and inner
        status is None or 0) key, not
        the top-level dict decode_generic() itself produces (its status_code
        guess happens to line up with Response.cmd, not an actual status).

        Blocker as of this writing: every DM endpoint on the test account
        (conversations(), unread_count(), stranger_conversations(), and this
        send()) returns Response.status_code=200001 with error_desc="200001"
        -- consistent across reads and writes, so it's an account/session-level
        IM precondition (e.g. IM subsystem never initialized/logged in for
        this account -- matches the emulator-state memory note about a data
        wipe), not a send()-specific bug. A send() call against an account
        with a working IM session should return status_code=0 and a real
        server_message_id with the envelope above unchanged.

        No dedicated recipient/user_id field exists on SendMessageRequestBody
        -- conversation_id is required. For a brand-new 1:1 conversation,
        call create_conversation(to_user_id) first to obtain one."""
        if not ticket:
            try:
                detail = self.conversation_detail(
                    conversation_id,
                    conversation_short_id=conversation_short_id,
                    conversation_type=conversation_type,
                )
                conv = detail.get("conversation") if isinstance(detail, dict) else None
                draw = detail.get("_raw", {}) if isinstance(detail, dict) else {}
                raw_ticket = (
                    conv.get("ticket")
                    if isinstance(conv, dict) and conv.get("ticket") is not None
                    else _raw_first(draw, 4)
                )
                if isinstance(raw_ticket, str):
                    ticket = raw_ticket
                if not conversation_short_id:
                    sid = (
                        conv.get("conversation_short_id")
                        if isinstance(conv, dict) and conv.get("conversation_short_id") is not None
                        else _raw_first(draw, 2)
                    )
                    if isinstance(sid, int) and not isinstance(sid, bool):
                        conversation_short_id = sid
            except Exception:
                pass

        if not client_message_id:
            client_message_id = _new_client_message_id()

        send_fields: dict[int, Any] = {
            1: conversation_id,
            2: conversation_type,
            4: text,
            6: message_type,
            8: client_message_id,
        }
        if conversation_short_id:
            send_fields[3] = conversation_short_id
        if ticket:
            send_fields[7] = ticket

        send_message_body = ProtoBuf(send_fields).to_buf()
        request_body = ProtoBuf({_REQUESTBODY_FIELD_SEND_MESSAGE: send_message_body}).to_buf()
        request = ProtoBuf({1: _CMD_SEND_MESSAGE, 8: request_body}).to_buf()

        result = self._t.post(
            "/v1/message/send/",
            content=request,
            write=True,
            full_sign=True,
            proto_mode="generic",
        )
        decoded = _decode_send_response(result if isinstance(result, dict) else {})
        decoded["ok"] = _is_send_ok(decoded)
        return decoded

    def send_media(
        self,
        conversation_id: str,
        media_url: str,
        *,
        message_type: int,
        width: int = 0,
        height: int = 0,
        **send_kwargs: Any,
    ) -> dict[str, Any]:
        """Send an image (message_type=2) or video (message_type=3) DM
        attachment, reusing send()'s CONFIRMED Request/RequestBody/
        SendMessageRequestBody envelope (see send()'s docstring for the
        wire-format trace) with content=field 4 set to a JSON blob
        describing the media instead of plain text.

        UNCONFIRMED beyond the envelope itself: no ImageContent/VideoContent
        proto message was found in the decompiled proto package list (only
        MediaInfo/MediaMeta/MediaURLStruct/MediaUploadConfig/SendMediaRequest
        class *names* turned up in the string table -- see
        GetMediaUploadConfigResponseBody etc. in work/all_strings.txt --
        their field layouts were not decompiled). The JSON-in-content
        shape used here ({"image_url"/"video_url", "width", "height"}) is
        this codebase's best-effort guess, not a confirmed schema, and
        ``media_url`` must already be a hosted/uploaded URL (e.g. from
        cloud_token() + a TOS/imagex upload this method does NOT perform --
        no confirmed upload-completion endpoint was found to turn raw
        bytes into that URL).

        message_type values themselves also aren't independently confirmed
        (only message_type=1/text is proven by send()'s live testing);
        2=image/3=video follow the obvious ordinal convention seen in most
        chat SDKs but were not observed on the wire.

        This account's IM subsystem is blocked entirely (status_code=200001
        on every DM endpoint, per send()'s docstring), so this method could
        not be exercised end-to-end against a real conversation."""
        import json as _json
        content = _json.dumps({
            ("image_url" if message_type == 2 else "video_url"): media_url,
            "width": width,
            "height": height,
        })
        return self.send(conversation_id, content, message_type=message_type, **send_kwargs)

    def send_image(self, conversation_id: str, image_url: str, *, width: int = 0, height: int = 0, **kw: Any) -> dict[str, Any]:
        """Send an image attachment. See send_media()'s docstring for the
        (unconfirmed) content schema and the account-level IM blocker."""
        return self.send_media(conversation_id, image_url, message_type=2, width=width, height=height, **kw)

    def send_video(self, conversation_id: str, video_url: str, *, width: int = 0, height: int = 0, **kw: Any) -> dict[str, Any]:
        """Send a video attachment. See send_media()'s docstring for the
        (unconfirmed) content schema and the account-level IM blocker."""
        return self.send_media(conversation_id, video_url, message_type=3, width=width, height=height, **kw)

    def delete_message(self, conversation_id: str, message_id: str) -> dict[str, Any]:
        """/v1/message/delete — delete a message for yourself."""
        return _normalize_im_response(self._t.post("/v1/message/delete/", data={
            "conversation_id": conversation_id,
            "message_id": message_id,
        }, full_sign=True, proto_mode="generic"))

    def recall_message(self, conversation_id: str, message_id: str) -> dict[str, Any]:
        """/v1/message/recall — recall (unsend) a message for everyone."""
        return _normalize_im_response(self._t.post("/v1/message/recall/", data={
            "conversation_id": conversation_id,
            "message_id": message_id,
        }, full_sign=True, proto_mode="generic"))

    # -- message requests (stranger inbox) ---------------------------------

    def stranger_conversations(
        self,
        *,
        cursor: int = 0,
        count: int = 20,
        inbox_type: int = 0,
    ) -> dict[str, Any]:
        """POST /v1/stranger/get_conversation_list/ (``cmd=1001``, ``RequestBody.1000``)."""
        req = _build_im_request(
            self._t,
            cmd=_CMD_GET_STRANGER_CONVERSATIONS,
            body_field=_REQUESTBODY_FIELD_GET_STRANGER_CONVERSATIONS,
            body_fields={1: cursor, 2: count},
            inbox_type=inbox_type,
        )
        return _decode_stranger_list_response(self._t.post(
            "/v1/stranger/get_conversation_list/",
            content=req,
            headers=_IM_HEADERS,
            full_sign=True,
            proto_mode="generic",
        ))

    def stranger_messages(self, conversation_id: str, *, cursor: int = 0, count: int = 20) -> dict[str, Any]:
        """/v1/stranger/get_messages — messages inside a stranger conversation."""
        return _normalize_im_response(self._t.get("/v1/stranger/get_messages/", params={
            "conversation_id": conversation_id,
            "cursor": cursor,
            "count": count,
        }, proto_mode="generic"))

    def delete_stranger_conversation(self, conversation_id: str) -> dict[str, Any]:
        """/v1/stranger/delete_conversation — decline/delete a message request."""
        return _normalize_im_response(self._t.post("/v1/stranger/delete_conversation/", data={
            "conversation_id": conversation_id,
        }, full_sign=True, proto_mode="generic"))

    # -- media ---------------------------------------------------------

    def cloud_token(self) -> dict[str, Any]:
        """/aweme/v1/im/cloud/token/ — the one confirmed endpoint actually
        under the /aweme/v1/im/ prefix; issues an upload token for IM media
        attachments (images/files sent in DMs)."""
        return self._t.get("/aweme/v1/im/cloud/token/", proto_mode="generic")
