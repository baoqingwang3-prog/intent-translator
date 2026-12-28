import unittest

from intent_translator_mcp.core import IntentCompiler, _extract_constraints
from intent_translator_mcp.models import CompileRequest


def compile_text(text, **kwargs):
    return IntentCompiler(profile={"language": "zh-CN", "schema_version": 1,
        "memory": {"adapter": "none"}, "phrase_mappings": {}},
        profile_exists=True, entrypoint="mcp").compile(
            CompileRequest(utterance=text, semantic_mode="off", **kwargs))


class BoundaryTests(unittest.TestCase):
    def test_word_in_goal(self):
        result = compile_text("重点验证视觉响应是否仍能独立识别未解释实例及剩余缺口。")
        self.assertFalse(result["intent_contract"]["prohibitions"])
        self.assertNotIn("禁止动作", str(result["prompt_source_map"]))

    def test_contrast(self):
        self.assertEqual(_extract_constraints("识别实例"), ("识别实例", []))
        self.assertEqual(_extract_constraints("分别核对数据"), ("分别核对数据", []))
        self.assertTrue(_extract_constraints("别修改文件")[1])


    def test_verb_after_lexical_suffix(self):
        for t in ("分别删除记录", "甄别是否需要修改", "判别上传是否失败", "核查组别结果",
                  "文档示例为“别删除文件”", "统计别名和类别", "不清楚应按什么标准判断"):
            with self.subTest(t=t):
                self.assertEqual(_extract_constraints(t), (t, []))
        self.assertTrue(compile_text("分别上传两份文件")["risk"]["confirmation_required"])

    def test_contrastive_object_order_and_permission(self):
        from intent_translator_mcp.core import _analyze_action_clauses as frames
        for old, new in (("甲稿", "乙稿"), ("乙稿", "甲稿"), ("“前稿”", "“后稿”")):
            for verb, action, suffix in (("删除", "delete", ""), ("上传", "transfer", "只")):
                text = f"别{verb}{old}，{suffix}{verb}{new}"
                with self.subTest(text=text):
                    moves = [x for x in frames(text) if x["predicate"] == action]
                    self.assertEqual([x["polarity"] for x in moves], ["prohibited", "asserted"])
                    self.assertIn(old, moves[0]["object"])
                    self.assertNotIn(new, moves[0]["object"])
                    self.assertIn(new, moves[1]["object"])
                    self.assertNotIn(old, moves[1]["object"])
        self.assertTrue(compile_text("别删除甲稿，删除乙稿")["risk"]["confirmation_required"])
        self.assertTrue(compile_text("别上传甲稿，只上传乙稿")["risk"]["confirmation_required"])

    def test_repeated_predicate_does_not_force_a_command(self):
        from intent_translator_mcp.core import _analyze_action_clauses as frames
        for tail in ("乙稿", "删除乙稿也不行", "删除乙稿？", "删除乙稿吗", "删除乙稿的事以后再说",
                     "删除乙稿会有风险", "删除乙稿前先问我", "删除甲稿"):
            with self.subTest(tail=tail):
                actions = frames("别删除甲稿，" + tail)
                self.assertFalse(any(a["predicate"] == "delete" and a["polarity"] == "asserted"
                                     and a["temporal_role"] == "current" for a in actions))

    def test_complete_guard_does_not_delay_independent_limits(self):
        from intent_translator_mcp.core import _analyze_action_clauses as frames
        a = frames("仅在复核通过后推导新结论，保留原表，不重复旧实验，不利用揭盲数据拟合")
        self.assertTrue(any(x["temporal_role"] == "conditional" for x in a))
        self.assertFalse(any("不重复" in x["text"] and x["temporal_role"] == "conditional" for x in a))
        self.assertIn("不重复旧实验", [x["text"] for x in a if x["polarity"] == "prohibited"])
        b = frames("如果失败，不发布")
        self.assertFalse(any(x["temporal_role"] == "current" and x["polarity"] == "asserted" for x in b))

    def test_distinct_targets(self):
        t = compile_text("别删除原稿，别删除附件")
        self.assertEqual({v["text"] for v in t["intent_contract"]["prohibitions"]},
                         {"别删除原稿", "别删除附件"})

    def test_active_and_deferred(self):
        from intent_translator_mcp.core import _analyze_action_clauses
        for t in ("别删除甲，只删除乙", "核查报告后别修改源数据，但请删除草稿"):
            with self.subTest(t=t):
                actions = _analyze_action_clauses(t)
                self.assertTrue(any(a["polarity"] == "asserted" and a["predicate"] == "delete" for a in actions))
                self.assertTrue(any(a["polarity"] == "prohibited" for a in actions))
        frames = _analyze_action_clauses("先别改源文件，核查失败后再修改副本")
        self.assertIn(("change", "conditional"), [(v["predicate"], v["temporal_role"]) for v in frames])
        self.assertIn(("change", "prohibited"), [(v["predicate"], v["polarity"]) for v in frames])

    def test_reminder_does_not_erase_veto(self):
        q = "别忘记识别不同类别，别发布报告"
        result = compile_text(q)
        self.assertEqual({c["action"] for c in result["intent_contract"]["prohibitions"]}, {"publish"})
        self.assertIn("别发布报告", str(result["prompt_source_map"]))

    def test_research_limits(self):
        q = "独立识别未解释实例及剩余缺口，不训练，不用Qwen，不利用揭盲数据拟合"
        c = compile_text(q)
        self.assertEqual({item["text"] for item in c["intent_contract"]["prohibitions"]},
                         {"不训练", "不用Qwen", "不利用揭盲数据拟合"})
        self.assertEqual(c["normalized_goal"], q)


    def test_choice_question_is_not_a_veto_or_an_order(self):
        from intent_translator_mcp.core import _analyze_action_clauses
        for question in ("要不要上传文件", "能不能删除原始记录", "要不要发布"):
            with self.subTest(question=question):
                self.assertEqual(_extract_constraints(question), (question, []))
                frames = _analyze_action_clauses(question)
                self.assertTrue(all(c["temporal_role"] == "conditional" for c in frames))
        t = "把报价单按币别排序"
        self.assertEqual(_extract_constraints(t), (t, []))
        self.assertTrue(_extract_constraints("按要求别删除原件")[1])

    def test_delayed_irreversible_rechecks_approval(self):
        r = compile_text("这个不要删，备份完成后再删除旧副本", authorization="granted")
        self.assertEqual(r["risk"]["reversible"], "no")
        self.assertTrue(r["clarification_required"])
        self.assertFalse(r["completion_contract"]["execute"])
        self.assertFalse(any(c["active_now"] for c in r["intent_contract"]["actions"]
                             if c["predicate"] == "delete"))
