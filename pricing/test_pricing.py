"""Hold pricing.py to the report's own calculator.

    python3 -I test_pricing.py      (no pytest needed)

The fixtures below are made up.  To also check the real sample reports against the numbers the
report page showed for them, point PRICING_SAMPLES at the folder holding model-to-message.txt
and anon-use.csv; those files stay out of the repo.
"""
import os
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import pricing as P  # noqa: E402

MESSAGE_REPORT = (
    "email,model_to_messages,gpt_messages,tool_to_messages\n"
    "a@example.edu,\"{'gpt-6-instant': 100, 'gpt-5.6-reasoning': 10, 'gpt-5.6-reasoning-pro': 2, 'gpt-5.6-reasoning-mini': 20}\",0,\"{'Search': 7}\"\n"
    "b@example.edu,\"{'gpt-6-instant': 50}\",0,\"{}\"\n")
SIMPLE = "email,model,prompts\na@example.edu,GPT-6.2 Thinking,10\na@example.edu,GPT-6.2 Pro,2\nb@example.edu,GPT-6.2 Instant,50\n"
TAB = "a@example.edu\tGPT-6.2 Thinking\t10\n"
BILL = (
    "date_partition,account_id,account_user_id,email,name,public_id,usage_type,usage_credits,usage_quantity,usage_units\n"
    "2026-11-01,x,u1,a@example.edu,A,p1,chat.completion.5.reasoning,100,10,counts\n"
    "2026-11-02,x,u1,a@example.edu,A,p1,chat.completion.5.pro,100,2,counts\n"
    "2026-11-02,x,u2,b@example.edu,B,p2,api.gpt_6_1_sol_text_input_v_1,50,1000000,tokens\n"
    "2026-11-03,x,u2,b@example.edu,B,p2,api.gpt_image_2_2026_04_21_text_input_v_1,5,40000,tokens\n")


class Guess(unittest.TestCase):
    def test_modes(self):
        for name, mode in [("gpt-5.6-reasoning-pro", "pro"), ("gpt-6.2-astra", "pro"), ("gpt-5.6-reasoning-mini", "mini"),
                           ("gpt-5.6-reasoning", "thinking"), ("GPT-6.2 Thinking", "thinking"), ("gpt-6-instant", "instant"),
                           ("gpt-5.3", "instant"), ("unknown", "unknown"), ("other", "unknown"),
                           ("chat.completion.5.reasoning", "thinking"), ("chat.completion.5.pro", "pro")]:
            self.assertEqual(P.guess(name), mode, name)


class Parse(unittest.TestCase):
    def test_message_report(self):
        p = P.parse(MESSAGE_REPORT)
        self.assertEqual(len(p["rows"]), 5)
        self.assertEqual(p["tools"], {"Search": 7})
        self.assertEqual({r["who"] for r in p["rows"]}, {"a@example.edu", "b@example.edu"})

    def test_simple_and_tab(self):
        self.assertEqual(len(P.parse(SIMPLE)["rows"]), 3)
        self.assertEqual(P.parse(TAB)["rows"], [{"who": "a@example.edu", "model": "GPT-6.2 Thinking", "n": 10.0}])

    def test_bill(self):
        p = P.parse(BILL)
        self.assertEqual(len(p["rows"]), 2)
        b = p["bill"]
        self.assertAlmostEqual(b["chat_usd"], 8.0)
        self.assertAlmostEqual(b["token_usd"], 2.0)       # 50 credits, image tokens excluded
        self.assertAlmostEqual(b["other_usd"], 0.2)
        self.assertEqual(b["token_people"], 1)
        self.assertFalse(b["has_instant"])
        self.assertEqual(p["days"], 3)


class Usage(unittest.TestCase):
    def test_edu_side(self):
        u = P.price_usage(MESSAGE_REPORT)
        self.assertEqual(u["months"], 12)
        self.assertAlmostEqual(u["totals"]["edu"], 10 * 0.40 + 2 * 2.00)   # mini and Instant free
        self.assertEqual(u["by_mode"]["mini"]["prompts"], 20)

    def test_api_side_matches_hand_sum(self):
        tok, rt = P.tokens(), P.rates()
        u = P.price_usage(SIMPLE, cached_share=0.5)
        want = sum(n * (tok[k]["ai"] * 0.5 * rt[P.MODEL_OF[k]]["i"] + tok[k]["ai"] * 0.5 * rt[P.MODEL_OF[k]]["c"]
                        + tok[k]["ao"] * rt[P.MODEL_OF[k]]["o"]) / 1e6 for k, n in [("thinking", 10), ("pro", 2), ("instant", 50)])
        self.assertAlmostEqual(u["totals"]["a1"], want)

    def test_break_even_is_where_the_api_meets_edu(self):
        u = P.price_usage(SIMPLE, cached_share=0.5)
        tok = P.tokens()
        for k in P.TIERS:
            tok[k]["ai"] = u["break_even_input_tokens"]
        again = P.price_usage(SIMPLE, cached_share=0.5, tok=tok)
        self.assertAlmostEqual(again["totals"]["a1"], again["totals"]["edu"], places=6)

    def test_overrides_and_bill_months(self):
        u = P.price_usage(MESSAGE_REPORT, mode_overrides={"gpt-5.6-reasoning-mini": "thinking"})
        self.assertAlmostEqual(u["totals"]["edu"], 30 * 0.40 + 2 * 2.00)
        self.assertEqual(P.price_usage(BILL)["months"], 1)


class Loop(unittest.TestCase):
    def test_formula(self):
        L = P.price_agent_loop(pages=3, tokens_per_page=1000, thinking_tokens=500, answer_tokens=500, model="sol")
        self.assertEqual(L["tokens"], {"reading_new": 1300 + 3000, "rereading_cached": 3 * 1300 + 1000 * 3, "thinking_and_answer": 1000})
        self.assertAlmostEqual(L["total_usd"], (4300 * 2 + 6900 * 0.10 + 1000 * 10) / 1e6)

    def test_output_left_out_is_the_measured_average_not_zero(self):
        m = P.FINDINGS["measured"]["tokens_per_prompt"]
        for model, mode in (("astra", "pro"), ("sol", "thinking")):
            L = P.price_agent_loop(5, 3000, model=model)
            self.assertEqual(L["tokens"]["thinking_and_answer"], m[mode]["out"])
            self.assertTrue(L["output_is_measured_average"])
            self.assertIn("measured", L["markdown"])
        # one size given: the other is zero, and nothing is called measured
        L = P.price_agent_loop(5, 3000, thinking_tokens=900)
        self.assertEqual(L["tokens"]["thinking_and_answer"], 900)
        self.assertFalse(L["output_is_measured_average"])
        self.assertNotIn("measured", L["markdown"])


class Interface(unittest.TestCase):
    """What server.py passes in."""
    def test_findings_with_no_topic_lists_them(self):
        self.assertEqual(P.findings(None)["topics"], P.TOPICS)
        self.assertIn("measured", P.findings("measured"))

    def test_loop_takes_a_model_name_or_none(self):
        self.assertEqual(P.price_agent_loop(2, 100, model=None)["model"], "gpt-6.2-astra")
        self.assertEqual(P.price_agent_loop(2, 100, model="gpt-6.2-sol")["model"], "gpt-6.2-sol")
        with self.assertRaises(ValueError):
            P.price_agent_loop(2, 100, model="turbo")

    def test_edu_is_priced_in_credits_and_dollars_together(self):
        p = P.price_prompt("pro")
        self.assertEqual((p["edu_credits"], p["edu_usd"]), (50, 2.0))
        self.assertAlmostEqual(p["edu_credits"] * p["usd_per_credit"], p["edu_usd"])
        self.assertIn("50 credits ($2.00)", p["markdown"])
        self.assertNotIn("2 credits", p["markdown"])
        self.assertIn("free", P.price_prompt("instant")["markdown"])
        self.assertIn("10 credits ($0.40)", P.price_agent_loop(2, 100, model="sol")["markdown"])

    def test_results_carry_markdown(self):
        self.assertIn("| Mini |", P.price_usage(SIMPLE)["markdown"])
        self.assertIn("Re-reading", P.price_agent_loop(2, 100)["markdown"])


class Report(unittest.TestCase):
    def test_sections(self):
        md = P.report(["per_question", "time_and_date", "brisbane", "caching", "edu_billing"])
        for h in ("What one question costs", "Does the system prompt change", "Brisbane", "repeated question", "How Edu bills"):
            self.assertIn(h, md)
        self.assertNotIn("—", md)   # no em dashes in reader-facing text
        self.assertIn("Your usage", P.report(["usage"], usage=P.price_usage(SIMPLE)))


def _stat(**kw):
    """A made-up search.json group: every statistic the same, so the arithmetic is easy to check."""
    base = {"calls": 1, "searches": 0, "pages": 0, "tool_chars": 0, "input": 1000, "cached": 0, "cache_write": 0,
            "output": 300, "reasoning": 0, "usd": 0, "new_input": 1000, "resent": 0, "first_input": 1000}
    base.update(kw)
    return {"turns": 3, **{k: {"mean": v, "p50": v, "p90": v * 2, "max": v * 3} for k, v in base.items()}}


FAKE_SEARCH = {
    "as_of": "2026-11-30", "runs": ["fixture"], "where": "",
    "modes": {
        "instant": {"label": "Instant", "model_group": "testbench-instant", "effort": "low",
                    "opening": _stat(), "followup": _stat(input=2000, new_input=2000, first_input=2000)},
        "search": {"label": "Search", "model_group": "testbench-search", "effort": "medium",
                   "opening": _stat(calls=10, searches=8, pages=2, input=100000, cached=80000, cache_write=10000,
                                    output=1000, new_input=18000, resent=82000, first_input=1200),
                   "followup": _stat(input=20000, cached=18000, new_input=20000)},
    },
}


class Search(unittest.TestCase):
    def setUp(self):
        self.saved, P.SEARCH = P.SEARCH, FAKE_SEARCH

    def tearDown(self):
        P.SEARCH = self.saved

    def test_one_turn_priced_with_cache_writes(self):
        r = P.price_search(people=1, chats_per_person_month=1, search_share=1.0, followups=0)
        # sol: 10,000 plain at $2, 80,000 cached at $0.10, 10,000 written at $2.50, 1,000 out at $10
        self.assertAlmostEqual(r["search_turn"]["usd"], (10000 * 2 + 80000 * 0.1 + 10000 * 2.5 + 1000 * 10) / 1e6)
        self.assertAlmostEqual(r["search_turn"]["usd_without_cache"], (100000 * 2 + 1000 * 10) / 1e6)
        self.assertAlmostEqual(r["search_turn"]["resent_share"], 0.82)
        self.assertAlmostEqual(r["per_month"]["with_search"]["usd"], r["search_turn"]["usd"])

    def test_share_scales_between_the_two(self):
        none = P.price_search(search_share=0)
        self.assertAlmostEqual(none["cost_multiple"], 1.0)
        half, full = P.price_search(search_share=0.5), P.price_search(search_share=1.0)
        w = half["per_month"]["without_search"]["usd"]
        self.assertAlmostEqual(half["per_month"]["with_search"]["usd"] - w, (full["per_month"]["with_search"]["usd"] - w) / 2)
        self.assertEqual(half["chats_per_month"], 100 * 20)

    def test_followups_carry(self):
        a, b = P.price_search(followups=0), P.price_search(followups=2)
        self.assertGreater(b["per_month"]["with_search"]["input"], a["per_month"]["with_search"]["input"])

    def test_levels_and_model(self):
        avg, heavy = P.price_search(), P.price_search(level="heavy")
        self.assertAlmostEqual(heavy["search_turn"]["input"], 2 * avg["search_turn"]["input"])
        self.assertEqual(heavy["plain_turn"]["input"], avg["plain_turn"]["input"])   # the plain mode stays at its average
        self.assertGreater(P.price_search(model="astra")["search_turn"]["usd"], avg["search_turn"]["usd"])

    def test_refusals(self):
        for kw in ({"search_share": 1.5}, {"level": "median"}, {"instead": "search"}, {"model": "luna"}, {"people": -1}):
            with self.assertRaises(ValueError, msg=kw):
                P.price_search(**kw)
        P.SEARCH = None
        with self.assertRaises(ValueError):
            P.price_search()

    def test_markdown(self):
        md = P.price_search()["markdown"]
        for h in ("## What search adds", "How it grows", "Without search", "With search"):
            self.assertIn(h, md)
        self.assertNotIn("—", md)


SAMPLES = os.environ.get("PRICING_SAMPLES")


@unittest.skipUnless(SAMPLES, "PRICING_SAMPLES not set")
class SameAsThePage(unittest.TestCase):
    """The numbers report.html showed for the two real samples on 2026-11-19."""
    def test_message_sample(self):
        u = P.price_usage(pathlib.Path(SAMPLES, "model-to-message.txt").read_text())
        self.assertEqual((u["people"], round(u["totals"]["edu"]), round(u["totals"]["a1"]), round(u["totals"]["w1"]), round(u["break_even_input_tokens"])),
                         (5, 564, 250, 11044, 5966))
        self.assertEqual((u["people_dearer_on_api_at_average"], u["of_them_free_only"], u["people_dearer_on_api_at_ceiling"]), (3, 1, 5))

    def test_bill_sample(self):
        u = P.price_usage(pathlib.Path(SAMPLES, "anon-use.csv").read_text())
        self.assertEqual((u["people"], round(u["totals"]["edu"], 2), round(u["totals"]["a1"], 2), round(u["break_even_input_tokens"])), (27, 554.8, 9.75, 385080))
        self.assertEqual((round(u["bill"]["token_usd"]), u["bill"]["token_people"]), (532, 6))


if __name__ == "__main__":
    unittest.main()
