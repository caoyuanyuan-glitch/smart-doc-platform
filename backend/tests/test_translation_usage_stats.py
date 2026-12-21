import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.api import translation as translation_module  # noqa: E402


class TranslationUsageStatsTest(unittest.TestCase):
    def setUp(self):
        translation_module._reset_translation_usage_stats()
        self.addCleanup(translation_module._reset_translation_usage_stats)

    def test_hybrid_memory_fallback_is_not_counted_as_ai(self):
        text = "记忆库命中文本"

        def fake_memory(*_args, allow_partial=True, **_kwargs):
            if allow_partial:
                translation_module._thread_locals.last_memory_hit_stats_qualified = True
                return "Memory translation", True
            translation_module._thread_locals.last_memory_hit_stats_qualified = False
            return None, False

        with (
            patch.object(
                translation_module,
                "_translate_hybrid_with_memory_fill",
                return_value=(None, False, False),
            ),
            patch.object(translation_module, "translate_with_memory", side_effect=fake_memory),
            patch.object(
                translation_module,
                "translate_with_ai",
                side_effect=HTTPException(status_code=500, detail="AI unavailable"),
            ),
        ):
            translated = translation_module._do_translate_raw(
                text, "hybrid", "kimi", "zh", "en", None
            )

        self.assertEqual(translated, "Memory translation")
        self.assertEqual(
            translation_module._snapshot_translation_usage_stats(),
            {
                "ai_char_count": 0,
                "memory_char_count": len(text),
                "ai_word_count": 0,
                "memory_word_count": translation_module._count_translatable_text_units(text),
            },
        )

    def test_hybrid_fill_without_memory_match_does_not_call_or_count_ai(self):
        empty_bundle = translation_module._build_memory_candidate_bundle([])

        with (
            patch.object(
                translation_module,
                "_get_memory_candidate_bundle",
                return_value=empty_bundle,
            ),
            patch.object(
                translation_module,
                "translate_with_ai",
                return_value="should not be used",
            ) as translate_ai,
        ):
            result = translation_module._translate_hybrid_with_memory_fill(
                "第一句。第二句。", "kimi", "zh", "en", None
            )

        self.assertEqual(result, (None, False, False))
        translate_ai.assert_not_called()
        self.assertEqual(
            translation_module._snapshot_translation_usage_stats(),
            {
                "ai_char_count": 0,
                "memory_char_count": 0,
                "ai_word_count": 0,
                "memory_word_count": 0,
            },
        )


if __name__ == "__main__":
    unittest.main()
