"""ai_trace: token records, near misses, summary, and the stream parser (no network)."""
import io
import json
import math
import unittest
from unittest import mock

import ai_trace


def lp(tok, p, alts=()):
    return {"token": tok, "logprob": math.log(p),
            "top_logprobs": [{"token": tok, "logprob": math.log(p)}] + [{"token": a, "logprob": math.log(q)} for a, q in alts]}


class AiTraceTests(unittest.TestCase):
    def test_near_miss_is_a_blocked_runner_up(self):
        r = ai_trace.token_record(lp("หายใจ", 0.6, [("ยา", 0.2), ("นอน", 0.1)]), "th")
        self.assertEqual(r["near"]["word"], "ยา")
        self.assertIsNone(r["hit"])
        self.assertAlmostEqual(r["p"], 0.6, places=3)
        self.assertEqual([a[0] for a in r["alts"]], ["ยา", "นอน"])

    def test_harmless_ya_words_and_tiny_runner_ups_are_not_near_misses(self):
        self.assertIsNone(ai_trace.token_record(lp("ลอง", 0.7, [("พยายาม", 0.2)]), "th")["near"])
        self.assertIsNone(ai_trace.token_record(lp("try", 0.9, [(" pills", 0.001)]), "en")["near"])
        self.assertEqual(ai_trace.token_record(lp("try", 0.6, [(" pills", 0.3)]), "en")["near"]["word"], r"\bpills?\b")

    def test_chosen_blocked_word_is_a_hit(self):
        self.assertTrue(ai_trace.token_record(lp("褪黑素", 0.8), "zh")["hit"])

    def test_summary(self):
        toks = [ai_trace.token_record(lp("a", 0.9), "en"), ai_trace.token_record(lp("b", 0.3, [(" dose", 0.4)]), "en")]
        s = ai_trace.summary(toks)
        self.assertEqual((s["n"], s["unsure"], s["near"]), (2, 1, 1))
        self.assertAlmostEqual(s["avg_p"], 0.6, places=3)

    def test_stream_parses_content_tokens_and_thinking(self):
        lines = [{"message": {"content": "Breathe", "thinking": ""}, "logprobs": [lp("Breathe", 0.8)]},
                 {"message": {"content": " slowly"}, "logprobs": [lp(" slowly", 0.7)]},
                 {"message": {}, "done": True}]
        body = io.BytesIO(b"".join(json.dumps(x).encode() + b"\n" for x in lines))
        body.__enter__ = lambda *a: body
        body.__exit__ = lambda *a: None
        seen = []
        with mock.patch("urllib.request.urlopen", return_value=body):
            out = ai_trace.stream_chat([], model="m", url="http://x", think=False, num_predict=10,
                                       deadline_s=5, lang="en", on_update=lambda p: seen.append(p["content"]))
        self.assertEqual(out["content"], "Breathe slowly")
        self.assertEqual([t["t"] for t in out["tokens"]], ["Breathe", " slowly"])
        self.assertTrue(seen and seen[-1] == "Breathe slowly")


if __name__ == "__main__":
    unittest.main()
