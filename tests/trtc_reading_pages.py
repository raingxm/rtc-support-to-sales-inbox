from api.documents.trtc_documents import ReadingPage
from api.documents.trtc_topics import PASSAGES


WEB_EN, WEB_ZH = PASSAGES[0].urls
JOIN = "await trtc.enterRoom({ roomId: 1234, sdkAppId, userId, userSig });"


def reading_page(*lines: str) -> ReadingPage:
    return ReadingPage(200, "<article>" + "".join(f"<p>{line}</p>" for line in lines) + "</article>")


def reading_pages() -> dict[str, ReadingPage]:
    return {
        WEB_EN: reading_page(JOIN, "If you need to use a string type roomId, use strRoomId."),
        WEB_ZH: reading_page(JOIN, "如果使用字符串房间号，请传入 strRoomId。"),
        "https://trtc.io/document/40140": reading_page(
            "-3301", "Failed to enter the room. Check onError for details.",
            "-100018", "Failed to verify UserSig. Check the signature parameters.",
        ),
        "https://trtc.io/zh/document/40140": reading_page(
            "-3301", "进入房间失败，具体错误请看 onError。",
            "-100018", "UserSig 校验失败，请核对参数。",
        ),
        "https://trtc.io/document/34385": reading_page(
            "Server-side Generation (Recommended for Production): Generate a UserSig on your backend.",
        ),
        "https://trtc.io/zh/document/34385": reading_page("服务端生成：将生成 UserSig 的代码部署到服务端。"),
        "https://trtc.io/document/39426": reading_page(
            "TRTC SDK 13.6", "OHOS: Flashlight zoom.", "TRTC SDK 13.5", "OHOS: Enable camera flash.",
        ),
        "https://trtc.io/zh/document/39426": reading_page(
            "Version 13.6", "OHOS：闪光灯缩放。", "Version 13.5", "OHOS：支持摄像头闪光灯。",
        ),
        "https://trtc.io/document/45169": reading_page(
            "Single-stream recording records the audio and video of each user separately, "
            "while mixed-stream recording combines them.",
        ),
        "https://trtc.io/zh/document/45169": reading_page("单流录制分别保存每路流，混流录制合并流。"),
        PASSAGES[-1].urls[0]: reading_page(
            "TRTC.createClient() + TRTC.createStream()", "TRTC.create()",
            "Enter room", "client.join()", "trtc.enterRoom()",
        ),
    }
