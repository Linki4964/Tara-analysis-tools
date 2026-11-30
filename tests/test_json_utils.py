import unittest

from tara_core.json_utils import parse_json_from_llm


class ParseJsonFromLlmTests(unittest.TestCase):
    def test_repairs_unquoted_attack_steps(self):
        raw = (
            '{"projectName":"系统架构画板","attackPaths":[{'
            '"attackSteps":[获取: 监听无线信道, 进入: 重放远程指令, '
            '横移: 控制TBOX, 实施: 下发恶意命令],"et":1}]}'
        )

        result = parse_json_from_llm(raw)

        self.assertEqual(
            result["attackPaths"][0]["attackSteps"],
            ["获取: 监听无线信道", "进入: 重放远程指令", "横移: 控制TBOX", "实施: 下发恶意命令"],
        )

    def test_preserves_valid_array_scalars_and_nested_values(self):
        raw = '{"items":[1,true,null,{"name":"ok"},["nested"]]}'

        result = parse_json_from_llm(raw)

        self.assertEqual(result["items"], [1, True, None, {"name": "ok"}, ["nested"]])

    def test_repairs_quotes_inside_bare_step_and_trailing_comma(self):
        raw = '{"attackSteps":[获取: 使用"公开"接口,实施: 控制车辆,]}'

        result = parse_json_from_llm(raw)

        self.assertEqual(result["attackSteps"], ['获取: 使用"公开"接口', "实施: 控制车辆"])


if __name__ == "__main__":
    unittest.main()
