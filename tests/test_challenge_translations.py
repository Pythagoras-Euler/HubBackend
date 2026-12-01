import ast
import json
import re
import unittest
from pathlib import Path


SRC = Path(__file__).resolve().parents[1] / "src"


class ChallengeTranslationTests(unittest.TestCase):
    def test_challenge_messages_keep_all_english_placeholders(self):
        tree = ast.parse((SRC / "static.py").read_text(encoding="utf-8"))
        table = next(
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "EN_STRINGTABLE" for t in node.targets)
        )
        chinese = json.loads((SRC / "languages/zh.json").read_text(encoding="utf-8"))
        keys = [key for key in table if "challenge" in key]
        self.assertGreater(len(keys), 30)
        for key in keys:
            with self.subTest(key=key):
                self.assertIn(key, chinese)
                self.assertEqual(
                    set(re.findall(r"\{\w+\}", table[key])),
                    set(re.findall(r"\{\w+\}", chinese[key])),
                )

    def test_recurring_message_has_no_stray_sentence(self):
        chinese = json.loads((SRC / "languages/zh.json").read_text(encoding="utf-8"))
        message = chinese["one_personal_recurring_challenge_uncompelted_increased_delivery_count"]
        self.assertNotIn("\n", message)
        self.assertIn("每轮目标运单数量提高", message)
        self.assertIn("{total_points}", message)


if __name__ == "__main__":
    unittest.main()
