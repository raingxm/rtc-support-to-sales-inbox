"""Pilot retrieval vocabulary, applicability and passage selectors."""

import re
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Passage:
    key: str
    urls: tuple[str, ...]
    selector: str
    english: str
    chinese: str

    def extract(self, lines: Sequence[str]) -> str | None:
        match = re.search(self.selector, "\n".join(lines), re.IGNORECASE | re.MULTILINE)
        return match["quote"] if match else None

    def explanation(self, chinese: bool) -> str:
        return self.chinese if chinese else self.english


def _reading_pages(number: int) -> tuple[str, str]:
    return f"https://trtc.io/document/{number}", f"https://trtc.io/zh/document/{number}"


_MIGRATION_URL = "https://web.sdk.qcloud.com/trtc/webrtc/doc/en/tutorial-07-info-v4-to-v5-migration.html"
_WEB_GUIDE = _reading_pages(48424)
_NATIVE_ERRORS = _reading_pages(40140)
PASSAGES = (
    Passage(
        "web-entry", _WEB_GUIDE,
        r"(?P<quote>^await trtc\.enterRoom\(\{(?=[^}]*sdkAppId)(?=[^}]*userId)(?=[^}]*userSig)"
        r"(?=[^}]*roomId)[^}]{1,350}\}\);?)",
        "For TRTC Web SDK v5, call trtc.enterRoom() on your TRTC instance. Pass sdkAppId, userId, "
        "userSig and the roomId, as in the official example.",
        "使用 TRTC Web SDK v5 时，在 TRTC 实例上调用 trtc.enterRoom()，传入 sdkAppId、userId、"
        "userSig 和 roomId。官方示例如下。",
    ),
    Passage(
        "web-room-id", _WEB_GUIDE,
        r"(?P<quote>^(?:If you need to use a string type roomId[^\n]*use (?:the )?strRoomId|"
        r"[^\n]*如果[^\n]*字符串[^\n]*请(?:使用|传入) strRoomId)[^\n]*$)",
        "For a string room ID in TRTC Web SDK v5, pass strRoomId to trtc.enterRoom().",
        "使用 TRTC Web SDK v5 进房时，如果房间标识是字符串，请在 trtc.enterRoom() 中传入 strRoomId。",
    ),
    Passage(
        "native-error-3301", _NATIVE_ERRORS,
        r"^-3301\n(?P<quote>(?:Failed to enter the room\.|进入房间失败)[^\n]*onError[^\n]*)",
        "In the native TRTC SDK, -3301 means room entry failed. Check the detailed error message in onError.",
        "在 TRTC 原生 SDK 中，-3301 表示进房失败。请查看 onError 中的具体错误信息。",
    ),
    Passage(
        "native-error-100018", _NATIVE_ERRORS,
        r"^-100018\n(?P<quote>(?:Failed to verify +UserSig|UserSig 校验失败)[^\n]*)",
        "In the native TRTC SDK, -100018 means UserSig verification failed. Check the signature parameters.",
        "在 TRTC 原生 SDK 中，-100018 表示 UserSig 校验失败。请核对签名参数。",
    ),
    Passage(
        "native-usersig", _reading_pages(34385),
        r"(?P<quote>^(?:Server-side Generation \(Recommended for Production\)|服务端生成：将生成 UserSig)"
        r"[^\n]*$)",
        "For production TRTC authentication, generate UserSig on your server.",
        "在生产环境中，请在服务端生成 TRTC 鉴权所需的 UserSig。",
    ),
    Passage(
        "ohos-flash-13.5", _reading_pages(39426),
        r"^(?:Version |TRTC SDK )13\.5\b[^\n]*\n"
        r"(?:(?!(?:Version |TRTC SDK )\d)[^\n]*\n){0,40}"
        r"(?P<quote>OHOS[:：] *(?![^\n]*(?:removed|disabled|unsupported|不支持|移除|取消|禁用))"
        r"(?:(?:Added )?support|enable|支持)[^\n]*(?:flash(?:light)?|闪光灯)[^\n]*)",
        "Yes. The TRTC App SDK 13.5 release notes list camera flashlight support for OHOS.",
        "支持。TRTC App SDK 13.5 的发布日志列出了 OHOS 摄像头闪光灯功能。",
    ),
    Passage(
        "cloud-recording", _reading_pages(45169),
        r"(?P<quote>^[^\n]*(?:Single-stream recording records the audio and video of each user"
        r"[^\n]*separately[^\n]*mixed-stream recording (?:records [^\n]*into one result|combines[^\n]*)"
        r"|单流录制[^\n]*(?:独立|单独|分别)[^\n]*混流录制[^\n]*(?:一个文件|合成|合并))[^\n]*$)",
        "Yes. In TRTC cloud recording, use single-stream recording for separate subscribed streams. "
        "Mixed-stream recording combines them into one result.",
        "可以。TRTC 云端录制中，使用单流录制分别保存订阅的流。混流录制会把它们合成为一路。",
    ),
    Passage(
        "web-migration", (_MIGRATION_URL,),
        r"(?P<quote>^TRTC\.createClient\(\) \+ TRTC\.createStream\(\)\nTRTC\.create\(\)"
        r"\nEnter room\nclient\.join\(\)\ntrtc\.enterRoom\(\))",
        "Room entry depends on the TRTC Web SDK version. Which package name and SDK version "
        "does your package.json list?",
        "不同版本的 TRTC Web SDK 使用不同的进房 API。请提供 package.json 中的包名和 SDK 版本。",
    ),
)
_BY_KEY = {passage.key: passage for passage in PASSAGES}
_OTHER_PRODUCT = re.compile(
    r"\b(?:twilio|agora|livekit|daily(?:\.co)?|zoom|vonage|100ms|cisco|webex|jitsi|dolby|"
    r"tuilivekit|tuicallkit|tencent\s+im)\b"
    r"|声网|腾讯云即时通信",
    re.IGNORECASE,
)
_WEB = r"\b(?:web|browser|javascript|trtc(?:-js|-sdk-v5))\b|浏览器|网页"
_NATIVE = r"\b(?:android|ios|ohos|native|windows|macos|trtccloudlistener|app sdk)\b|原生|安卓|鸿蒙"
_OTHER_PLATFORM = r"\b(?:flutter|react native|electron|mobile web|mini[ -]?program)\b|小程序"
_NAMED_SDK = re.compile(r"\b([A-Z][\w.-]+) (?:Web |Video |RTC )?(?:SDK|Engine)\b")
_EXPLICIT_VERSION = re.compile(r"\bv(\d+)|(?:\bsdk|\bversion|版本)\s+(\d+)(?:\.\w+)?", re.IGNORECASE)
_RELEASE_NUMBER = r"(\d+)(?:\.(\d+)(?:\.(\d+|x))?)?\b"
_PACKAGE_VERSION = r"\btrtc-sdk-v5[\"']?\s*(?::\s*)?[\"']?[~^]?\s*"
_SDK_RELEASE = re.compile(
    rf"(?:{_PACKAGE_VERSION}|\bv\s*|(?:\bsdk|\bversion|版本)\s+v?){_RELEASE_NUMBER}", re.IGNORECASE,
)
_VERSION_REPLY = re.compile(rf"\s*(?:{_PACKAGE_VERSION}|v)?{_RELEASE_NUMBER}[\"'。.!]?\s*", re.IGNORECASE)
_V4 = r"\b(?:v4(?:\b|\d)|(?:(?:sdk|版本)\s*)4\.(?:x|\d+)|trtc-js-sdk\b|createclient|client\.join)\b"
_V5 = r"\b(?:v5(?:\b|\d)|(?:(?:sdk|版本)\s*)5\.(?:x|\d+)|trtc-sdk-v5|enterroom|trtc\.create)\b"
_JOIN = r"\b(?:enterroom|join|joining|enter|entering|roomid|userid|sdkappid)\b|进房|进入房间|加入房间"
_RECORDING = r"\brecord(?:ing|ings|ed)?\b|录制|录像"
_RECORD_MODE = r"\b(?:single.stream|mixed.stream|separat\w*|combin\w*|participant|individual\w*)\b|单流|混流|分开|分别|每路|各自|单独"
_RECORD_OUTSIDE_SCOPE = (
    r"\b(?:client.side|local|sdk|aws|s3|azure|gcs|gcp|storage|webhook|mp4|m3u8|hls|file format|"
    r"was|were|did|check whether|verify whether)\b|本地|客户端|上传|存储|回调|格式|任务"
)
_ENTRY_FAILURE = r"\b(?:error|fail\w*|invalid|reject\w*|unable|can.?t|cannot)\b|失败|报错|错误码|进不去"


def is_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


def _versions(text: str) -> set[str]:
    return {prefixed or named for prefixed, named in _EXPLICIT_VERSION.findall(text)}


def _other_product(text: str) -> bool:
    return bool(_OTHER_PRODUCT.search(text)) or any(
        name not in {"TRTC", "Web", "App", "Android", "Native", "OHOS", "HarmonyOS", "The", "Our", "RTC"}
        for name in _NAMED_SDK.findall(text)
    )


def web_sdk_version(messages: Sequence[str]) -> tuple[int, int, int] | None:
    for message in reversed(messages):
        version_reply = web_version_reply(message)
        releases = {version_reply.groups()} if version_reply else set(_SDK_RELEASE.findall(message))
        if releases:
            if len(releases) != 1:
                return None
            (major, minor, patch), = releases
            if not minor:
                return None
            return int(major), int(minor), int(patch) if patch.isdecimal() else 0
    return None


def web_version_reply(message: str) -> re.Match[str] | None:
    match = _VERSION_REPLY.fullmatch(message.strip().strip("\"'"))
    return match if match and match[2] else None


def web_corpus_applies(messages: Sequence[str]) -> bool:
    product_resolved = False
    platform_resolved = False
    version_resolved = False
    for message in reversed(messages):
        if not product_resolved:
            if _other_product(message):
                return False
            product_resolved = _has(r"\btrtc\b|腾讯云实时音视频", message)
        if not platform_resolved:
            if _has(_OTHER_PLATFORM, message) or _has(
                r"\b(?:android|ios|ohos|windows|macos|app sdk)\b|安卓|鸿蒙", message,
            ):
                return False
            platform_resolved = _has(_WEB + r"|trtc\.enterroom|\bjs\b", message)
        if not version_resolved:
            versions = _versions(message)
            if versions - {"5"} or _has(_V4, message):
                return False
            version_resolved = bool(versions) or _has(_V5, message)
    return True


def clarification(messages: Sequence[str]) -> str | None:
    for message in reversed(messages):
        if _has(r"\b(?:trtc|tuilivekit|agora|twilio)\b", message) and not _has(r"\blivekit\b", message):
            break
        if _has(r"\blivekit\b", message):
            return (
                "请问您指的是 LiveKit、腾讯云 TRTC 的 TUILiveKit，还是 TRTC SDK？"
                if is_chinese(messages[-1])
                else "Do you mean LiveKit, Tencent RTC’s TUILiveKit, or the TRTC SDK?"
            )
    return None


def _topic(messages: Sequence[str]) -> str | None:
    latest = messages[-1]
    previous = list(reversed(messages[:-1]))
    prior = next((message for message in previous if (
        _has(_WEB, message) or _has(_NATIVE, message) or _has(_OTHER_PLATFORM, message) or _other_product(message)
    )), "")
    prior_version = next((message for message in previous if (
        _versions(message) or _has(_V4, message) or _has(_V5, message)
    )), "")
    if _other_product(latest) or (_other_product(prior) and not _has(r"\btrtc\b", latest)):
        return None
    if _has(
        r"task-[\w-]+|上传成功|成功时间|\b(?:yesterday|last night)\b|" + _OTHER_PLATFORM,
        latest,
    ):
        return None

    web = _has(_WEB, latest) or _has(r"createclient|trtc\.enterroom", latest)
    native = _has(_NATIVE, latest)
    versions = _versions(latest)
    v4, v5 = ("4" in versions or _has(_V4, latest)), ("5" in versions or _has(_V5, latest))
    web_context = web or (not native and _has(_WEB, prior))
    if web_context and versions - {"4", "5"}:
        return None
    if web_context and v4 and v5 and not native:
        return "web-migration"
    if native and not web:
        if _has(r"(?<!\d)-3301(?!\d)", latest):
            return "native-error-3301"
        if _has(r"(?<!\d)-100018(?!\d)", latest):
            return "native-error-100018"
        releases = set(re.findall(r"\b\d+\.\d+\b", latest))
        if releases == {"13.5"} and _has(r"\bohos\b|鸿蒙", latest) and _has(r"flash|torch|闪光灯|补光灯", latest):
            return "ohos-flash-13.5"
        if _has(r"usersig", latest) and _has(r"generat|authenticat|生成|鉴权", latest):
            return "native-usersig"
    if _has(_RECORDING, latest) and _has(_RECORD_MODE, latest) and not _has(_RECORD_OUTSIDE_SCOPE, latest):
        return "cloud-recording"

    # Carry version only into a related follow-up. A new platform or explicit version
    # takes precedence, including switching away from the supported SDK.
    if native or v4 or _has(_ENTRY_FAILURE, latest):
        return None
    prior_versions = _versions(prior_version)
    if not v5 and (prior_versions - {"5"} or _has(_V4, prior_version)):
        return None
    prior_v5 = _has(_WEB, prior) and not _has(_OTHER_PLATFORM, prior) and (
        "5" in prior_versions or _has(_V5, prior_version)
    )
    if web and _has(_JOIN, latest) and not v5 and not prior_v5:
        return "web-migration"
    if not web_context or not (v5 or prior_v5):
        return None
    if _has(
        r"str(?:ing)?roomid|string (?:type )?room (?:id|identifier)|room (?:id|identifier).{0,12}string"
        r"|字符串.{0,8}房间|房间.{0,8}字符串",
        latest,
    ):
        return "web-room-id"
    if _has(_JOIN, latest) or (v5 and _has(_JOIN, prior)):
        return "web-entry"
    return None


def candidates(messages: Sequence[str]) -> tuple[tuple[Passage, str], ...]:
    """Rank matching passages by the current turn's language."""
    if not messages or (key := _topic(messages)) is None:
        return ()
    passage = _BY_KEY[key]
    urls = passage.urls[::-1] if is_chinese(messages[-1]) else passage.urls
    return tuple((passage, url) for url in urls)
