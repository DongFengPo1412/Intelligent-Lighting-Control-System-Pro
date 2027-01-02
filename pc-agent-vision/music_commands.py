"""Ground spoken song requests in the local catalog before any playback."""

from contextlib import nullcontext
import random
import re

from music_library import normalized, search_words
from turn_scope import CommandCancelled, check_command


def parse_music_request(text, *, include_mentions=False):
    text = text.strip().strip("。！!，, ")
    text = re.sub(r"^(?:助手|红莉栖|克里斯|牧濑红莉栖|克里斯蒂娜)[，,\s]*", "", text)
    text = re.sub(r"^(?:请你?|麻烦你?)?(?:帮我|给我|跟我|替我|为我)?", "", text).strip()
    # ASR homophone repairs for music playback and demo tracks
    # A genuine negative '不放' must not be repaired into a playback instruction.
    text = re.sub(r"^(?:伯访|伯仿|拨放|播发|博访|泊放|百放|放播|波放|包放)", "播放", text)
    text = re.sub(r"周杰[人仁轮伦]", "周杰伦", text)
    text = re.sub(r"米[津金斤今][玄弦悬元]?[师師诗思]?", "米津玄師", text)
    text = re.sub(r"(?:[七起气期漆7][里理米礼李你笔][香箱乡相湘祥])", "七里香", text)
    text = re.sub(r"(?:[青清轻倾春][花华画化][瓷词慈磁池辞])", "青花瓷", text)
    text = re.sub(r"(?:[发法伐花髮][如儒汝入][雪血学穴])", "发如雪", text)
    text = re.sub(r"(?:莱蒙|雷蒙|来蒙|莱门|雷门|来梦|乐门)", "Lemon", text)
    if re.search(r"米津|播放|想听|要听|来一?首|放一?首", text) and "柠檬" in text:
        text = text.replace("柠檬", "Lemon")
    compact = normalized(text)
    controls = {
        "下一首": "next",
        "换一首": "next",
        "切下一首": "next",
        "换首歌": "next",
        "上一首": "previous",
        "回到上一首": "previous",
        "停止音乐": "stop",
        "音乐停止": "stop",
        "停止播放": "stop",
        "停止播放音乐": "stop",
        "播放停止": "stop",
        "停止放歌": "stop",
        "停止唱歌": "stop",
        "关掉音乐": "stop",
        "关闭音乐": "stop",
        "把音乐关了": "stop",
        "把音乐停了": "stop",
        "停下音乐": "stop",
        "关音乐": "stop",
        "停音乐": "stop",
        "暂停音乐": "pause",
        "暂停播放": "pause",
        "暂停播放音乐": "pause",
        "音乐暂停": "pause",
        "暂停": "pause",
        "继续播放": "resume",
        "恢复播放": "resume",
        "继续播放音乐": "resume",
        "恢复播放音乐": "resume",
        "继续音乐": "resume",
        "恢复音乐": "resume",
        "继续放歌": "resume",
        "接着放": "resume",
        "接着播放": "resume",
        "继续唱": "resume",
        "继续": "resume",
        "别唱了": "stop",
        "停掉音乐": "stop",
        "音乐停一下": "stop",
        "切换到下一首": "next",
        "播放下一首": "next",
        "下一首歌": "next",
        "播放上一首": "previous",
        "正在播放什么歌": "status",
        "现在放的什么歌": "status",
        "这是什么歌": "status",
        "单曲循环": "repeat_one",
        "列表循环": "repeat_all",
        "取消循环": "repeat_off",
        "随机播放": "shuffle",
        "随机放首歌": "shuffle",
        "顺序播放": "sequential",
    }
    # Look at the original punctuation before dispatching a normalized verb.
    # The chat gateway also needs to distinguish a mention from ordinary chat,
    # since it normally stops music before starting a spoken response.
    if controls.get(compact) == "status":
        return dict(action="status")
    quoted = text.startswith(("“", "‘", '"', "'", "「", "『", "《"))
    question = bool(re.search(r"[？?]|(?:吗|呢)$", text))
    withdrawal = r"(?:取消|算了|撤销)(?:一下)?(?:吧|了|啊|呀|啦)?"
    withdrawn = bool(re.search(withdrawal + "$", compact))

    # Use stripped qualifiers only to protect a mention. Dispatch explicit
    # commands against the original compact text, never the stripped verb.
    negative = r"(?:不要|别|不想|不用|禁止|不)"

    def mentions_control(phrase):
        if phrase in controls:
            return True
        verb = re.sub(r"^(?:我)?(?:暂时|现在|先)?(?:能不能|能否|可以|可不可以|怎么|如何|为什么)?", "", phrase)
        verb = re.sub(rf"^{negative}?(?:再)?", "", verb)
        verb = re.sub(r"(?:这首歌(?:曲)?|当前(?:歌曲|曲目|音乐))", "音乐", verb)
        if verb in controls or verb.rstrip("了吧啊呀啦吗呢") in controls:
            return True
        verb = re.sub(r"^(?:把音乐)?(?:先)?", "", verb)
        verb = re.sub(r"一下(?=(?:音乐)?[了吧啊呀啦吗呢]*$)", "", verb)
        return verb in controls or verb.rstrip("了吧啊呀啦吗呢") in controls

    negated_play = re.match(rf"^(?:我)?(?:暂时|先)?{negative}(?:再)?(?:播放|点播|放一首|听)", compact)
    reference = re.match(r"""^[“‘「『《"'](.+?)[”’」』》"']""", text)
    if negated_play or (reference and (text.startswith("《") or normalized(reference[1]) in controls)):
        return dict(action="mention") if include_mentions else None
    if quoted or question or withdrawn:
        verb = re.sub(rf"(?:吗|呢|{withdrawal})$", "", compact)
        if include_mentions and (mentions_control(verb) or re.match(r"^(?:播放|点播|放一首|我想听)", verb)):
            return dict(action="mention")
        return None
    if compact in controls:
        return dict(action=controls[compact])
    if include_mentions and mentions_control(compact):
        return dict(action="mention")
    # Negations and indirect questions must not trigger playback.
    if re.search(
        r"[？?]|不要|别放|别播|不放|不播|不想听|能不能不|怎么|如何|为什么|是什么|播放.*(?:吗|怎么样)$",
        text,
    ):
        return None
    pick = re.fullmatch(
        r"(?:播放|选|就)?\s*第\s*([一二三四五六七八九十]|\d{1,2})\s*[首手个](?:\s*吧)?", text
    )
    if pick:
        raw = pick[1]
        return dict(
            action="choose",
            number=(
                int(raw) if raw.isdecimal() else "一二三四五六七八九十".index(raw) + 1
            ),
        )
    match = re.fullmatch(
        r"(?:(?:我)?(?:想听|想要听|要听|想放|要放|点播|点一首|点首)|播放|放一下|放一首|放首|来一首|来首|来点|放点|播一首|播首)(.*)",
        text,
    )
    if not match:
        return None
    query = re.sub(r"^(?:一下|一首|首)", "", match[1]).strip()
    query = query.replace("演唱的", "的").replace("唱的", "的")
    query = re.sub(r"(?:这首歌|这首歌曲|这首音乐|吧|听听)$", "", query).strip()
    if normalized(query) in ("音乐光环", "音乐随动", "频谱", "音乐流体"):
        return None
    collection = bool(re.search(r"(?:的歌|的歌曲|的音乐)$", query))
    query = re.sub(r"(?:的歌曲|的音乐|的歌)$", "", query).strip(' 《》"“”')
    if normalized(query) in ("音乐", "歌", "歌曲", "一首歌", "点音乐", "点歌"):
        query = ""
    return dict(action="play", query=query, collection=collection or not query)


class MusicCommands:
    def __init__(self, library, playback):
        self.library, self.playback = library, playback

    def handle(self, text):
        request = parse_music_request(text)
        if request is None:
            return None
        try:
            action = request["action"]
            if action == "status":
                # Serialize with the queue handoff, including uploads that
                # intentionally have no catalog entry. Never speak over audio.
                player = self.playback.player
                with self.playback.operations, getattr(player, "operations", nullcontext()):
                    current = self.playback.current
                    phase = self.playback.playback_phase()
                if phase == "stop_pending":
                    message = "设备尚未确认音乐停止。"
                elif phase == "idle":
                    message = "当前没有正在播放的音乐。"
                else:
                    source = self.label(current) if current else "临时上传的音频"
                    message = {
                        "preparing": "正在准备音频：",
                        "sending": "正在发送音频：",
                        "simulated": "正在播放（模拟）：",
                        "paused": "已暂停：",
                    }[phase] + source
                return self.reply(message, speak=False)
            if action == "stop":
                self.playback.stop()
                return self.reply(
                    "音乐已停止。", spoken_reply="音乐已停止。\n音楽を停止したわ。"
                )
            if action == "pause":
                self.playback.pause()
                return self.reply(
                    "音乐已暂停。", spoken_reply="音乐已暂停。\n音楽を一時停止したわ。"
                )
            if action == "resume":
                result = self.playback.resume()
                return self.resumed(result)
            if action in ("next", "previous"):
                result = self.playback.step(1 if action == "next" else -1)
                return self.started(result)
            if action.startswith("repeat_"):
                self.playback.set_options(
                    repeat={"one": "one", "all": "all", "off": "off"}[action[7:]]
                )
                return self.reply(
                    {
                        "repeat_one": "已设置单曲循环。",
                        "repeat_all": "已设置列表循环。",
                        "repeat_off": "已取消循环，按列表顺序播放到末尾。",
                    }[action],
                    speak=not self.playback.player.running,
                )
            if action in ("shuffle", "sequential"):
                self.playback.set_options(
                    order="shuffle" if action == "shuffle" else "sequential"
                )
                if action == "shuffle" and not self.playback.player.running:
                    return self.select("", True)
                return self.reply(
                    "已设置随机播放。" if action == "shuffle" else "已设置顺序播放。",
                    speak=not self.playback.player.running,
                )
            if action == "choose":
                with self.playback.state:
                    ticket = self._ticket()
                    choices = self.playback.candidates
                number = request["number"]
                if not 1 <= number <= len(choices):
                    return self.reply("请先点歌，再按列出的候选编号选择。")
                return self._play_match(ticket, choices[number - 1])
            return self.select(request["query"], request.get("collection", False))
        except CommandCancelled:
            raise
        except (OSError, ValueError, ConnectionError, RuntimeError) as exc:
            return self.reply("音乐操作失败：" + str(exc), speak=False, error=True)

    def select(self, query, collection=False):
        if not isinstance(query, str) or len(query) > 300:
            raise ValueError("点歌内容无效。")
        check_command()
        ticket = self._ticket()
        if self.library.scanning:
            return self.reply("曲库正在扫描，请稍后再点歌。")
        matches = (
            self.library.ranked_matches(query)
            if collection and self.playback.order != "shuffle"
            else self.library.all_matches(query)
        )
        if not matches:
            suggestions = self.library.suggest(query)
            if suggestions:
                top = suggestions[0]
                distinct = (
                    len(suggestions) == 1
                    or top["match_score"] - suggestions[1]["match_score"] >= 0.08
                )
                if top["strong_match"] and distinct:
                    matches = [top]
                else:
                    if not self._publish_choices(ticket, suggestions):
                        return self._expired()
                    return self.reply(
                        "可能是以下歌曲，请说“播放第几首”确认：\n"
                        + "\n".join(
                            f"{i+1}. {self.label(t)}" for i, t in enumerate(suggestions)
                        ),
                        spoken_reply="可能找到了你要的歌曲，请看网页候选编号，确认要播放哪一首。\n候補が見つかったわ。画面の番号で曲を選んでね。",
                    )
        if not matches:
            message = (
                "曲库尚未配置或目录不可用，请先在网页中设置音乐文件夹。"
                if not self.library.tracks
                else "曲库中没有找到“" + query + "”，可以换个歌名、歌手或在网页搜索。"
            )
            return self.reply(message)
        if collection:
            selected = (
                random.choice(matches)
                if self.playback.order == "shuffle"
                else matches[0]
            )
            return self._play_match(ticket, selected, query)
        words = "".join(search_words(query))
        def _clean_title(title):
            return re.sub(r"[（(](?:标清|高清|超清|原版|伴奏|Live|live|MV|mv)[）)]", "", str(title)).strip()
        exact = [
            t
            for t in matches
            if normalized(t["title"]) == words
            or normalized(t["artist"] + t["title"]) == words
            or normalized(_clean_title(t["title"])) == words
            or normalized(t["artist"] + _clean_title(t["title"])) == words
        ]
        if len(exact) == 1:
            matches = exact
        if len(matches) == 1:
            return self._play_match(ticket, matches[0])
        options = matches[:10]
        if not self._publish_choices(ticket, options):
            return self._expired()
        lines = [
            f"{i + 1}. {self.label(t)}" for i, t in enumerate(options)
        ]
        return self.reply(
            f"找到 {len(matches)} 首匹配歌曲，请说“播放第几首”，或补充歌手、版本：\n"
            + "\n".join(lines),
            spoken_reply="找到多首匹配歌曲，请看网页候选编号，或补充歌手和版本。\n複数の曲が見つかったわ。画面の番号を選ぶか、歌手やバージョンを教えてね。",
        )

    def _ticket(self):
        # Ranking and phonetic matching can outlive a successful rescan
        # or a manual command. Recheck under the queue lock before commit.
        return self.library.catalog_revision, self.playback.selection_epoch

    def _expired(self):
        return self.reply("曲库或播放状态已更新，请重新点歌。", speak=False, error=True)

    def _publish_choices(self, ticket, options):
        with self.playback.operations, self.playback.state:
            check_command()
            if ticket != self._ticket():
                return False
            self.playback.selection_epoch += 1
            self.playback.candidates = options
            return True

    def _play_match(self, ticket, track, scope=""):
        with self.playback.operations:
            check_command()
            if ticket != self._ticket():
                return self._expired()
            result = self.playback.play(track["id"], scope=scope)
        return self.started(result)

    @staticmethod
    def label(track):
        return (track["artist"] + " - " if track["artist"] else "") + track["title"]

    def reply(self, message, speak=True, error=False, spoken_reply=None):
        # A failed lookup or request for clarification must not speak over a track.
        player = getattr(self.playback, "player", None)
        if getattr(player, "running", False) or getattr(player, "stop_pending", False):
            speak = False
        return dict(reply=message, speak=speak, error=error, spoken_reply=spoken_reply)

    def started(self, result):
        return self._requested(result, "播放")

    def resumed(self, result):
        return self._requested(result, "续播")

    def _requested(self, result, action):
        # Catch immediate transport failures without waiting for a song to end.
        # A first write only signals progress. Final confirmation is asynchronous.
        attempt = getattr(self.playback.player, "cancel", None)
        request_id = result.get("music_attempt")
        error = result.get("error")
        if request_id and request_id == getattr(attempt, "request_id", None):
            attempt.progress.wait(0.08)
            status = self.playback.status()
            if status.get("music_attempt") == request_id:
                error = status["error"]
        current = result.get("current") or {"title": "当前歌曲", "artist": ""}
        text = f"已提交{action}请求：{self.label(current)}"
        if error:
            text = f"{action}未确认：{self.label(current)}（{error}）"
        return dict(self.reply(text, speak=False, error=bool(error)), music_attempt=request_id)
