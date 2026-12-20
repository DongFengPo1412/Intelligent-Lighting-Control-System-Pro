"""Pure turn policy; acoustic capture/playback remains the listener's responsibility."""

import re


class ConversationSession:
    END_PHRASES = {
        "结束对话",
        "结束聊天",
        "结束会话",
        "结束吧",
        "对话结束",
        "停止聊天",
        "再见",
        "明天见",
        "回头见",
        "下次聊",
        "先不聊了",
        "先休息了",
        "先这样",
        "就到这里",
        "不用听了",
        "不用了",
        "退下吧",
        "退下",
        "退出",
        "休眠",
        "晚安",
        "拜拜",
        "おやすみ",
        "さようなら",
        "バイバイ",
    }

    NEGATIONS = ("不要", "别", "不能", "禁止", "先别", "不是", "不准", "不想", "不打算", "不希望")

    def __init__(self, continuous=True):
        self.continuous = continuous

    @classmethod
    def keep_open(cls, text: str) -> bool:
        # Check the original utterance before punctuation removal, ASR repair
        # or model fallback. Leaving a game does not end a voice session.
        compact = re.sub(r"[\s，。、.!,！~～]", "", text or "")
        return (any(neg in compact for neg in cls.NEGATIONS)
                or bool(re.search(r"[?？]|[吗呢]$|怎么|如何|意思|什么|游戏|街机|卡带|[“”「」]", compact)))

    @classmethod
    def should_end(cls, text: str) -> bool:
        if not text or cls.keep_open(text):
            return False
        clean = re.sub(r"[\s，。！、.!,~～]", "", text)
        clean = re.sub(r"^(?:好的?|行|谢谢你?|请|那就|那)+", "", clean)
        return clean in cls.END_PHRASES or clean.rstrip("吧啦啊了") in cls.END_PHRASES

    def after_reply(self):
        return self.continuous
