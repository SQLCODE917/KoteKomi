"""Standard-library-only consumer tests using fabricated labels."""
import json
import re
import unittest

from answer_envelope import EnvelopeError, FENCE_START, unwrap_answer


def never_duplicate(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate key")
        result[name] = value
    return result


def parse_synthetic_response(text):
    """An illustrative caller check for a two-field synthetic answer."""
    answer = json.loads(unwrap_answer(text), object_pairs_hook=never_duplicate)
    if type(answer) is not dict or answer.keys() != {"decision", "evidence"}:
        raise ValueError("answer shape")
    if answer["decision"] not in ("support", "hold"):
        raise ValueError("unknown decision")
    evidence = answer["evidence"]
    if type(evidence) is not list or any(type(v) is not str or not re.fullmatch(r"E[1-9]\d*", v) for v in evidence):
        raise ValueError("evidence shape")
    if answer["decision"] == "support" and not evidence:
        raise ValueError("evidence required")
    return answer


def fenced(text, ending="\n"):
    return FENCE_START + "json" + ending + text + ending + FENCE_START


class SyntheticCheckpointTests(unittest.TestCase):
    raw = '{"decision":"support","evidence":["E1"]}'

    def test_raw_and_fenced_agree(self):
        self.assertEqual(parse_synthetic_response(self.raw), parse_synthetic_response(fenced(self.raw)))
        self.assertEqual(parse_synthetic_response(" \r\n" + fenced(self.raw,"\r\n") + "\t "),
                         parse_synthetic_response(self.raw))

    def test_payload_is_exactly_preserved(self):
        payload = ' \t{"note":"caf\u00e9"}\n'
        self.assertEqual(unwrap_answer(fenced(payload)), payload)

    def test_complete_single_wrapper_only(self):
        valid = fenced(self.raw)
        for text in (valid + "\n" + valid, valid + "\ntrailing prose", valid[:-1], fenced(valid),
                     valid.replace("json", "JSON", 1)):
            with self.subTest():
                with self.assertRaises(EnvelopeError):
                    parse_synthetic_response(text)

    def test_leading_prose_and_non_json_whitespace_fail(self):
        for text in ("leading prose\n" + fenced(self.raw), "\u00a0" + fenced(self.raw)):
            with self.subTest():
                with self.assertRaises(json.JSONDecodeError):
                    parse_synthetic_response(text)

    def test_duplicate_keys_and_incomplete_json_fail(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            parse_synthetic_response(fenced('{"decision":"hold","decision":"support","evidence":["E1"]}'))
        with self.assertRaises(json.JSONDecodeError):
            parse_synthetic_response(fenced(self.raw[:-1]))

    def test_envelope_cannot_repair_invalid_answers(self):
        for payload in ('{"decision":"support","evidence":"E1"}',
                        '{"decision":"support","evidence":["somewhere"]}',
                        '{"decision":"support","evidence":[]}'):
            with self.subTest():
                with self.assertRaises(ValueError):
                    parse_synthetic_response(fenced(payload))


if __name__ == "__main__":
    unittest.main(verbosity=2)
