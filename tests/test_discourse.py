import unittest

from pydantic import ValidationError

from intent_translator_mcp.core import IntentCompiler, _analyze_action_clauses, _extract_constraints
from intent_translator_mcp.discourse import Reading, Link, project
from intent_translator_mcp.models import CompileRequest
from intent_translator_mcp.presentation import compact_envelope
from intent_translator_mcp.zh_scope import mask_quotes


def link(span, role="request", target="", prior="", guard=""):
    return Link(span=span, role=role, target=target, prior=prior, guard=guard)


def resolve(current, prior, *links, relation="new"):
    return project(current, prior, Reading(relation=relation, links=list(links)))


class DiscourseTests(unittest.TestCase):
    def test_closed_payload(self):
        for text in ('「别上传，别删除原稿」', '『别上传，别删除原稿』', '《别上传》',
                     '“层次「别上传，别删除」”', '「甲「别上传」别删除」',
                     '"test \\"别发布\\"，别删除"', chr(96)*3+'“别发布\n别删除'+chr(96)*3):
            s = '解释'+text+'，别修改原稿'
            with self.subTest(s=s):
                self.assertEqual(mask_quotes(s), '解释'+' '*len(text)+'，别修改原稿')
                target = _extract_constraints(s)[1]
                self.assertTrue(target)
                self.assertTrue(all('改' in r['text'] and '上传' not in r['text'] for r in target))

    def test_open_quote_and_real_trailing_veto(self):
        for s in ('「引号不全，别删除原件', '原文写着「别付款」，别删除原件', '文档里写着“别发”。别删除原件'):
            with self.subTest(s=s):
                self.assertIn('delete', {x['action'] for x in _extract_constraints(s)[1]})

    def test_modal_and_focus(self):
        for s in ('不得不检查', '别光看论文，还得读代码', '不要只看分数', '不能不检查原始数据'):
            with self.subTest(s=s):
                self.assertFalse(_extract_constraints(s)[1])
                self.assertFalse(any(c["polarity"] == "prohibited" for c in _analyze_action_clauses(s)))
                self.assertTrue(project(s, '')["operators"])
        self.assertTrue(_extract_constraints('请勿联网')[1])
        self.assertTrue(_extract_constraints('别只看报告，别上传原文')[1])
        self.assertTrue(all(c["temporal_role"] == "conditional" for c in _analyze_action_clauses('不得不发布')))

    def test_context_links(self):
        r = resolve("后者别动，前者继续。", "先核甲，再核乙，不训练。",
                    link("后者别动", "forbid", "后者", "乙"), link("前者继续", prior="甲"),
                    relation="extend")
        self.assertFalse(r['issues'])
        self.assertEqual(r["links"][0]["antecedent"], [6, 7])
        self.assertTrue(r["retained_limits"])
        self.assertIsNone(r['semantic_acceptance'])
        self.assertFalse(r['authorizes'])

    def test_no_invented_or_ambiguous_anchor(self):
        for old, new in (("甲和甲", "甲"), ("甲和乙", "丙"), ("", "甲"), ("「甲」", "甲")):
            self.assertTrue(resolve('继续', old, link('继续', prior=new), relation="extend")["review"])
        self.assertTrue(resolve('别发布，别发布', '', link('别发布', 'forbid'))["review"])
        self.assertTrue(resolve('「不要发布」', '', link('「不要发布」', 'request'))["review"])
        self.assertTrue(resolve('只改正文', '', link('只改正文', target='图注'))["review"])

    def test_omitted_limit_and_reversal(self):
        r = resolve("核查数据，别发布", "", link("核查数据"))
        self.assertTrue(r['gaps'])
        self.assertIn("unaccounted_limit", r["issues"])
        self.assertIn("embedded_positive", resolve("别发布", "", link("别发布", "forbid"),
                                                           link("发布", "request"))["issues"])
        r = resolve("改成直接发布", "不发布", link("改成直接发布", "replace", prior="发布"), relation="revise")
        self.assertIn("possible_override", r["issues"])

    def test_guard_locality_and_stop(self):
        r = resolve("如果一致，再汇总", "", link("再汇总", guard="如果一致"))
        self.assertFalse(r["review"])
        self.assertEqual(r["links"][0]["guard"], [0, 4])
        self.assertTrue(resolve("再汇总", "", link("再汇总", guard="如果一致"))["review"])
        self.assertTrue(resolve("停止发送", "", link("停止发送"), relation="stop")["review"])
        self.assertTrue(resolve("删除", "", link("删除", "request"), link("删除", "forbid"))["review"])

    def test_no_grants_from_native_reading(self):
        compiler = IntentCompiler(profile={"language":"zh-CN","schema_version":1,"memory":{"adapter":"none"},
                                           "phrase_mappings":{}}, profile_exists=True, entrypoint="mcp")
        x = CompileRequest(utterance="把原稿上传到外部", pending_action="保留原稿", semantic_mode="off")
        f = Reading(relation="extend", links=[link(x.utterance, "request", prior="原稿")])
        plain = compiler.compile(x)
        result = compiler.compile(x.model_copy(update={"turn_reading":f}))
        self.assertFalse(compact_envelope(result)['turn_semantics']['authorizes'])
        self.assertEqual(plain['completion_contract'], result['completion_contract'])
        self.assertEqual(plain['tool_gateway']['decision'], result['tool_gateway']['decision'])
        self.assertEqual(plain['intent_contract']['authorization']['action_digest'],
                         result['intent_contract']['authorization']['action_digest'])
        self.assertTrue(result["risk"]["confirmation_required"])
        with self.assertRaises(ValidationError):
            Reading(relation="new", links=[link("看")], approved=True)

    def test_linked_restatement_only(self):
        s = "或者说完全理解中文语义"
        self.assertIsNone(project(s, ""))
        r = project(s, "请修复中文语义")
        self.assertTrue(r["review"])
        self.assertEqual(r["relation"], "restate_candidate")
        self.assertIsNone(project("解释“或者说”", "先看报告"))

    def test_inverted_references_and_real_ambiguity(self):
        text = "后者别动，前者继续。"
        wrong = resolve(text, "甲、乙", link("后者别动", "forbid", "后者", "甲"),
                        link("前者继续", "request", "前者", "乙"), relation="revise")
        self.assertIn("antecedent_order", wrong["issues"])
        right = resolve(text, "甲、乙", link("后者别动", "forbid", "后者", "乙"),
                        link("前者继续", "request", "前者", "甲"), relation="revise")
        self.assertFalse(right["issues"])
        unclear = resolve("改它", "甲、乙", link("改它", "uncertain"), relation="ambiguous")
        self.assertTrue(unclear["review"])
        self.assertFalse(unclear["authorizes"])

    def test_quantifier_scope_and_retention(self):
        r = resolve("不限领域", "", link("不限领域", "require", "领域"))
        self.assertFalse(r["issues"])
        self.assertEqual(r["operators"][0]["operator"], "open_set")
        r = resolve("别只看分数", "", link("别只看分数", "forbid", "只看分数"))
        self.assertEqual(r["links"][0]["role"], "expand_coverage")
        r = resolve("别只看分数", "", link("别只看分数", "forbid", "分数"))
        self.assertTrue(r["review"])
        r = resolve("表格改成曲线，其他不变", "生成表格，不外发",
                    link("表格改成曲线", "replace", "曲线", "表格"),
                    link("其他不变", "require", "其他", "不外发"), relation="revise")
        self.assertFalse(r["review"])
        self.assertEqual(r["links"][1]["role"], "retain_limit")
        self.assertTrue(r["retained_limits"])

    def test_condition_cannot_disappear(self):
        q = "如果数据可用，再统一复算"
        case = resolve(q, "", link("如果数据可用", "condition"), link("再统一复算"))
        self.assertIn("missing_condition", case["issues"])

    def test_fallback_cannot_reassert_forbidden_predicate(self):
        compiler = IntentCompiler(profile={"language":"zh-CN","schema_version":1,"memory":{"adapter":"none"},
                                           "phrase_mappings":{}}, profile_exists=True, entrypoint="mcp")
        for t in ("不允许删除草稿", "未经同意不能删除原件", "严禁删除原图",
                  "没说要发布", "你不用担心删除文件", "他为什么不上传附件", "不小心发布了旧版，怎么处理"):
            with self.subTest(text=t):
                e = compiler.compile(CompileRequest(utterance=t, semantic_mode="off"))
                self.assertFalse(any(x["active_now"] for x in e["intent_contract"]["actions"]
                                     if x["predicate"] in {"delete", "transfer", "publish"}))
                self.assertFalse(e["completion_contract"]["execute"])

    def test_grammatical_force(self):
        for t in ("统计别针的数量", "能说明为什么不上传吗", "谁说过不要更新吗", "我没有禁止访问"):
            self.assertFalse(_extract_constraints(t)[1])
        for t in ("不得改写", "未经许可不能公开", "先不用联网", "严禁导出原始材料", "无论如何都别覆盖底稿"):
            self.assertTrue(_extract_constraints(t)[1])
