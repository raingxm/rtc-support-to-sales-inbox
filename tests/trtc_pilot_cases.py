"""The six trial questions and four cross-language rewrites from issue #25."""

from typing import NamedTuple


class PilotCase(NamedTuple):
    name: str
    question: str
    passage: str | None
    expected_reply: str
    expected_quote: str | None


CASES = (
    PilotCase("entry-zh", "我在 Web SDK 5.x 中已经拿到了 UserSig，进房时要传哪些参数？",
              "web-entry", "传入 sdkAppId、userId、userSig 和 roomId", "trtc.enterRoom"),
    PilotCase("error-en", "Our native Android app gets `-3301` in `TRTCCloudListener.onError` right after entering. What does it mean?",
              "native-error-3301", "room entry failed", "onError"),
    PilotCase("release-zh", "TRTC App SDK 13.5 的 OHOS 能不能打开摄像头闪光灯？发布日志怎么写的？",
              "ohos-flash-13.5", "支持。", "闪光灯"),
    PilotCase("recording-en", "Can TRTC save each subscribed participant separately instead of combining them into one recording?",
              "cloud-recording", "use single-stream recording", "mixed-stream recording"),
    PilotCase("mixed-web", "Web 上我这边写的是 `TRTC.createClient()`，同事给的代码是 `trtc.enterRoom()`，应该怎么进房？",
              "web-migration", "请提供 package.json 中的包名和 SDK 版本", "client.join()"),
    PilotCase("unknown-task", "昨天晚上任务 `task-example-001` 的录制到底有没有上传成功？请直接给成功时间。",
              None, "这次答不了。", None),
    PilotCase("entry-en", "I have a UserSig for TRTC Web v5. What goes into the call that lets a user join a room?",
              "web-entry", "Pass sdkAppId, userId, userSig and the roomId", "trtc.enterRoom"),
    PilotCase("error-zh", "安卓原生 SDK 一进房就报 -3301，应该怎么找原因？",
              "native-error-3301", "进房失败", "onError"),
    PilotCase("release-en", "Does the OHOS build of TRTC App SDK 13.5 let me turn on the camera torch?",
              "ohos-flash-13.5", "camera flashlight support", "flash"),
    PilotCase("recording-zh", "TRTC 云端能把每路参与者的流分别录制成文件吗？",
              "cloud-recording", "使用单流录制", "混流录制"),
)
