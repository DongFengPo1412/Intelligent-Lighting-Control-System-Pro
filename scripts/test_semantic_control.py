"""Pure planning tests; --live additionally calls Ollama without touching hardware."""
import argparse
import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pc-agent-vision'))
from semantic_control import EFFECTS, SemanticControl, exact_plan, validate_plan, from_wire, to_wire, explicit_parameters, plain_knowledge_question


CASES = [
    ('我要睡了，把整块板子熄掉', 0), ('整个灯板亮成红色就行', 1),
    ('让屏幕亮成一整片蓝色', 2), ('给整块灯板铺上绿色', 3),
    ('我想让彩色波浪在灯板上流动起来', 4), ('想看看北极天空那种柔和呼吸的光', 5),
    ('来一道划破夜空的流星', 6), ('像露营时仰望满天繁星那样', 7),
    ('让整个屏幕轮流变换不同颜色', 8), ('想看雨点随机往下掉', 9),
    ('水面被石子打中，一圈圈扩散开那种', 10), ('给我露个开心的笑脸', 11),
    ('显示一个伤心落泪的脸', 12), ('换一张没有情绪的脸', 13),
    ('让那个会眨眼的动态表情出来', 14), ('让灯跟着音乐节奏跳动', 15),
    ('显示AI对话唤醒时的反馈画面', 16), ('回到红莉栖陪伴我的那个形象', 17),
    ('想玩一局小蛇吃食物', 19), ('展示贪吃蛇的得分看板', 20),
    ('我想玩堆积方块消行的游戏', 21), ('显示方块游戏的结算分数', 22),
    ('把桌面变得像壁炉旁一样暖', 23), ('来点黑客屏幕上绿色数字往下落的感觉', 24),
    ('用沙漏给我计时三分钟', 25),
    ('不要红灯，换成满天星光', 7),
    ('红灯和蓝灯有什么区别？', None), ('你喜欢看星星吗？', None),
    ('别改灯效，也不要关灯', None), ('今天我很难过', None),
]


def literal_action(mode):
    if mode in (19, 21):
        return {'tool': 'start_game', 'value': {19: 33, 21: 41}[mode]}
    return {'tool': 'set_light_mode', 'value': mode}


class PlanningTests(unittest.TestCase):
    def test_duration_to_whole_seconds(self):
        for duration, seconds in [('1.5分钟', 90), ('一百二十秒', 120), ('一个半小时', 5400),
                                  ('两百零五秒', 205), ('半分钟', 30), ('半小时', 1800),
                                  ('十一分', 660), ('24小时', 86400), ('1秒', 1)]:
            self.assertEqual(exact_plan('倒计时' + duration + '。')['actions'],
                             [{'tool': 'start_countdown', 'value': seconds}], duration)

    def test_unclear_or_invalid_numbers_do_not_execute(self):
        for duration in ('0秒', '-1分钟', '1.5秒', '24.5小时', '1,5分钟', '一百二秒', '十十秒', '半秒'):
            self.assertEqual(exact_plan('倒计时' + duration), {'kind': 'clarify', 'actions': []}, duration)
        for game in ('一百二十', '120', '零', '十十'):
            self.assertEqual(exact_plan('我想玩' + game + '号游戏'), {'kind': 'clarify', 'actions': []})
        self.assertEqual(exact_plan('我想玩一百零一号游戏')['actions'], [{'tool': 'start_game', 'value': 101}])

    def test_preserve_exact_cartridge_titles(self):
        import arcade_catalog as catalog
        catalog._init_catalog()
        self.assertEqual(len(catalog._CATALOG_CACHE), 101)
        for gid, entry in catalog._CATALOG_CACHE.items():
            command = "我想玩" + entry["name"]
            self.assertEqual(exact_plan(command), {
                "kind": "control", "actions": [{"tool": "start_game", "value": gid}]}, command)

    def test_device_quantities_are_not_game_ids(self):
        from arcade_catalog import find_arcade_games
        for template, end in [('打开第{}个灯珠', 256), ('打开第{}个灯效', 31), ('打开第{}首歌', 101)]:
            for n in range(1, end + 1):
                text = template.format(n)
                self.assertFalse(find_arcade_games(text), text)
                self.assertEqual(exact_plan(text)['kind'], 'clarify', text)
        for text in ('打开第2个风扇', '打开第2台设备'):
            self.assertFalse(find_arcade_games(text))
            self.assertFalse((exact_plan(text) or {}).get('actions'))
        for text in ('打开3个灯', '启动第3个灯光模式', '打开1号灯效', '打开第三首歌', '打开1号游戏，不启动',
                     '打开第33个红色灯珠', '打开第3盏蓝灯', '开启第5种炫彩灯效', '打开3个红灯'):
            self.assertEqual(exact_plan(text)['actions'], [])
            plan = {'kind': 'control', 'actions': [{'tool': 'start_game', 'value': 1}]}
            self.assertEqual(validate_plan(plan, user_text=text)['actions'], [])

    def test_units_take_precedence_over_arcade_numbers(self):
        from arcade_catalog import find_arcade_games
        for n in range(1, 102):
            for text, seconds in [(f'打开{n}分钟倒计时', 60*n), (f'启动{n}秒倒计时', n)]:
                self.assertEqual(exact_plan(text)['actions'], [{'tool': 'start_countdown', 'value': seconds}])
                self.assertFalse(find_arcade_games(text))
            self.assertEqual(exact_plan(f'启动第{n}款游戏')['actions'], [{'tool': 'start_game', 'value': n}])
        for text, tool, value in [('打开1.5分钟倒计时', 'start_countdown', 90),
                                  ('开启五分钟的倒计时', 'start_countdown', 300),
                                  ('打开30%的亮度', 'set_brightness', 18),
                                  ('开启30%的音量', 'set_volume', 30),
                                  ('玩2048', 'start_game', 43)]:
            self.assertEqual(SemanticControl().plan(text)['actions'], [{'tool': tool, 'value': value}])
        for text in ('我想玩1.5号游戏', '打开第-1款游戏', '我想玩1，2号游戏',
                     '打开1.5秒倒计时', '打开101%的亮度', '打开1 2号游戏', '打开3分钟',
                     '打开第负一款游戏', '打开一点五号游戏', '启动1.2.3号游戏'):
            self.assertEqual(exact_plan(text), {'kind': 'clarify', 'actions': []}, text)
        self.assertEqual(validate_plan({'kind': 'control', 'actions': [{'tool': 'start_game', 'value': 5}]},
                                       user_text='请设置5分钟倒计时')['kind'], 'clarify')

    def test_test_feedback_is_chat_even_after_prior_control_turns(self):
        history = [{'role':'user','content':'切换成绿色'},
                   {'role':'assistant','content':'已切换为绿灯。'}]
        for text in ('然后有短的提示音。', '然后回答也很正常。', '中文后面有日语。',
                     '音量目前正常，没有问题。'):
            self.assertEqual(SemanticControl().plan(text, history), {'kind':'chat','actions':[]})

    def test_knowledge_questions_skip_planning_without_swallowing_controls(self):
        for query in ('给我介绍一下胆小鬼博弈。', '请解释幸存者偏差。'):
            self.assertEqual(SemanticControl().plan(query), {'kind':'chat','actions':[]})
        for query in ('请解释量子力学，然后开灯。', '为什么灯不亮，切换成绿色。'):
            self.assertFalse(plain_knowledge_question(query))

    def test_worldline_mode_and_tool_do_not_create_a_false_conflict(self):
        wire=to_wire(actions=[{'tool':'set_light_mode','value':28},{'tool':'trigger_steins_gate_worldline','value':0}])
        self.assertEqual(from_wire(wire),{'kind':'control','actions':[{'tool':'trigger_steins_gate_worldline','value':0}]})

    def test_explicit_numeric_clauses_exclude_negation_and_questions(self):
        self.assertEqual(explicit_parameters('倒计时五分钟，同时把灯光亮度降到一半'), {'brightness': 30})
        self.assertEqual(explicit_parameters('图案不用改，只把播报声音调到六十'), {'volume': 60})
        self.assertEqual(explicit_parameters('亮度调到50%'), {'brightness': 30})
        self.assertEqual(explicit_parameters('不要把亮度调到十'), {})
        self.assertEqual(explicit_parameters('为什么把亮度调到十'), {})

    def test_catalog_matches_actual_firmware_enum(self):
        import re
        source = (Path(__file__).resolve().parents[1] / 'firmware-s3/main/display/display_types.h').read_text(encoding='utf-8')
        block = source.split('enum class DisplayMode', 1)[1].split('};', 1)[0]
        modes = {name:int(value) for name,value in re.findall(r'(\w+)\s*=\s*(\d+)', block)}
        # ARCADE_GAME is entered through validated cartridge selection, not a
        # generic light-mode plan. Keep every other physical effect covered.
        self.assertEqual(set(EFFECTS), {value for name,value in modes.items() if name != 'ARCADE_GAME'})
        from pro_control import DIRECT_MODES
        self.assertNotIn(modes['ARCADE_GAME'], DIRECT_MODES)

    def test_contradictory_timer_never_reaches_hardware(self):
        wire = to_wire(actions=[{'tool': 'start_countdown', 'value': 180}])
        wire['stop_countdown'] = True
        with self.assertRaises(ValueError):
            from_wire(wire)

    def test_every_mode_has_a_literal_route_except_parameterized_timer(self):
        for mode, (name, _, _) in EFFECTS.items():
            if mode == 25:
                continue
            self.assertEqual(exact_plan('我想看' + name)['actions'], [literal_action(mode)])

    def test_invalid_and_ambiguous_plans_never_execute(self):
        for value in (18, 32, -1, True, '2'):
            with self.assertRaises(ValueError):
                validate_plan({'kind': 'control', 'actions': [{'tool': 'set_light_mode', 'value': value}]})
        with self.assertRaises(ValueError):
            validate_plan({'kind': 'chat', 'actions': [{'tool': 'set_light_mode', 'value': 2}]})
        plan = validate_plan({'kind': 'control', 'actions': [
            {'tool': 'set_light_mode', 'value': 1}, {'tool': 'set_light_mode', 'value': 2}]})
        self.assertEqual(plan['kind'], 'clarify')

    def test_no_literal_negation_or_question_match(self):
        for text in ('不要红灯', '红灯是什么', '为什么天空是蓝色的', '喜欢红色', '别关灯'):
            self.assertIsNone(exact_plan(text))


def live(report):
    planner = SemanticControl()
    results = []
    for text, expected in CASES:
        start = time.perf_counter()
        try:
            plan = planner.plan(text)
            actions = plan['actions']
            if expected is None:
                passed = not actions
            elif expected == 25:
                passed = actions == [{'tool': 'start_countdown', 'value': 180}]
            else:
                passed = actions == [literal_action(expected)]
            item = {'text': text, 'expected_mode': expected, 'plan': plan, 'passed': passed}
        except Exception as error:
            item = {'text': text, 'passed': False, 'error': str(error)}
        item['seconds'] = round(time.perf_counter() - start, 3)
        results.append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)
        if report:
            Path(report).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    failures = [item for item in results if not item['passed']]
    print(f'{len(results) - len(failures)}/{len(results)} semantic cases passed', flush=True)
    return bool(failures)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--report')
    args = parser.parse_args()
    if args.live:
        raise SystemExit(live(args.report))
    unittest.main(argv=[sys.argv[0]], verbosity=2)
