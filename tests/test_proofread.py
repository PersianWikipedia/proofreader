#!/usr/bin/env python3
"""Unit tests for proofread script.

Tests are grouped by the stage of the pipeline they cover (see the docstring
of `proofread.py`). Most tests are offline: reference data is built in memory
and a fake spell checker replaces Hunspell. Tests that need access to
Wikipedia run only if the environment variable RUN_NETWORK_TESTS is set.
"""
#
# (C) Pywikibot team, 2015-2023
#
# Distributed under the terms of the MIT license.
#
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import proofread
from proofread import IssueType, ReferenceData

ZWNJ = "‌"
REPO_DIR = Path(__file__).resolve().parent.parent


class FakeSpellChecker:
    """Stands in for Hunspell: a word is valid if it is in `valid_words`."""

    def __init__(self, valid_words=(), suggestions=None):
        self.valid_words = set(valid_words)
        self.suggestions = suggestions or {}

    def valid(self, word):
        return word in self.valid_words

    def suggest(self, word):
        return list(self.suggestions.get(word, []))


def make_ref(common="", dictionary="", **kwargs):
    """Builds a small ReferenceData. `common` and `dictionary` are
    space-separated words."""
    return ReferenceData(
        common_words=frozenset(common.split()),
        dictionary_words=frozenset(dictionary.split()),
        **kwargs
    )


def make_static_ref(blacklist="", whitelist=""):
    """Loads the real, static reference files, but replaces the two files that
    are refreshed from the wiki (blacklist and whitelist) with the given text,
    so the test doesn't depend on the current state of the wiki."""
    return proofread.load_ref_data(blacklist_text=blacklist, whitelist_text=whitelist)


def issues_of(findings, issue_type):
    return [f for f in findings if f["type"] == issue_type]


def words_of(findings, issue_type):
    return sorted(f["word"] for f in issues_of(findings, issue_type))


def check(text, ref=None, spellchecker=None, title="صفحه"):
    """Runs the whole pipeline on a piece of wikitext."""
    ref = ref or make_ref()
    spellchecker = spellchecker or FakeSpellChecker()
    return proofread.find_issues(title, "\n" + text + "\n", "", ref, spellchecker)


# ---------------------------------------------------------------------------
# Nonstandard characters
# ---------------------------------------------------------------------------

class TestNonstandardCharacters(unittest.TestCase):

    def test_normalize_replaces_arabic_letters(self):
        self.assertEqual(proofread.normalize_persian_characters("سفير"), "سفیر")
        self.assertEqual(proofread.normalize_persian_characters("ايران"), "ایران")
        self.assertEqual(proofread.normalize_persian_characters("كتاب"), "کتاب")
        self.assertEqual(proofread.normalize_persian_characters("موسى"), "موسی")

    def test_normalize_replaces_presentation_forms(self):
        # ﻛ (U+FEDB, isolated-looking kaf) and ﻳ (U+FEF3, initial yeh)
        self.assertEqual(proofread.normalize_persian_characters("ﻛتاب"), "کتاب")
        self.assertEqual(proofread.normalize_persian_characters("ﻳران"), "یران")

    def test_normalize_removes_direction_marks(self):
        self.assertEqual(proofread.normalize_persian_characters("ایران‏"), "ایران")

    def test_normalize_leaves_standard_text_alone(self):
        for word in ("سفیر", "ایران", "کتاب" + ZWNJ + "ها", "گچ", "ژاله"):
            self.assertEqual(proofread.normalize_persian_characters(word), word)

    def test_regex_detects_nonstandard_characters(self):
        for word in ("سفير", "ايران", "كتاب", "موسى", "ایران‏", "ﻛتاب"):
            self.assertIsNotNone(proofread.NONSTANDARD_CHARACTER_REGEX.search(word), word)

    def test_regex_ignores_standard_characters(self):
        for word in ("سفیر", "ایران", "کتاب", "موسی", "کتاب" + ZWNJ + "ها", "hello"):
            self.assertIsNone(proofread.NONSTANDARD_CHARACTER_REGEX.search(word), word)


# ---------------------------------------------------------------------------
# Regression test for the original bug report
# ---------------------------------------------------------------------------

class TestMissedNonstandardCharacter(unittest.TestCase):
    """In "سفير و نماینده دائم ايران در سازما" both سفير and ايران use the
    Arabic ي. The old code removed items from a list while iterating over it,
    so depending on the (random) order of the words, one of them was missed or
    reported with the wrong type."""

    TEXT = "سفير و نماینده دائم ايران در سازما"
    COMMON = "و نماینده دائم در سفیر ایران"

    def run_pipeline(self):
        ref = make_ref(common=self.COMMON)
        # Hunspell knows all words but سازما (whatever the dictionaries say)
        spellchecker = FakeSpellChecker(self.COMMON.split())
        return check(self.TEXT, ref, spellchecker)

    def test_both_arabic_yeh_words_are_found(self):
        findings = self.run_pipeline()
        self.assertEqual(words_of(findings, IssueType.NONSTANDARD_CHARACTER),
                         sorted(["سفير", "ايران"]))

    def test_nonstandard_words_are_not_also_reported_as_typos(self):
        findings = self.run_pipeline()
        self.assertEqual(words_of(findings, IssueType.TYPO), ["سازما"])

    def test_suggestion_is_the_normalized_word(self):
        by_word = {f["word"]: f for f in self.run_pipeline()
                   if f["type"] == IssueType.NONSTANDARD_CHARACTER}
        self.assertEqual(by_word["سفير"]["suggestions"], ["سفیر"])
        self.assertEqual(by_word["ايران"]["suggestions"], ["ایران"])

    def test_result_does_not_depend_on_hash_seed(self):
        """Python randomizes the order of set items per process; the result
        must be the same for all orders."""
        code = (
            "import sys, json; sys.path.insert(0, %r)\n"
            "import proofread\n"
            "from tests.test_proofread import TestMissedNonstandardCharacter as T\n"
            "r = T('run_pipeline').run_pipeline()\n"
            "print(json.dumps([(int(f['type']), f['word']) for f in r], ensure_ascii=False))\n"
        ) % str(REPO_DIR)
        outputs = set()
        for seed in range(8):
            env = dict(os.environ, PYTHONHASHSEED=str(seed), PYTHONWARNINGS="ignore")
            completed = subprocess.run(
                [sys.executable, "-c", code], cwd=REPO_DIR, env=env,
                capture_output=True, text=True, check=True)
            outputs.add(completed.stdout.strip())
        self.assertEqual(len(outputs), 1, outputs)


# ---------------------------------------------------------------------------
# Word checks
# ---------------------------------------------------------------------------

class TestWordChecks(unittest.TestCase):

    def test_clean_text_has_no_findings(self):
        ref = make_ref(common="این یک متن درست است")
        self.assertEqual(check("این یک متن درست است", ref), [])

    def test_unknown_word_rejected_by_spellchecker_is_a_typo(self):
        ref = make_ref(common="این یک است")
        spellchecker = FakeSpellChecker(suggestions={"متنن": ["متن"]})
        findings = check("این یک متنن است", ref, spellchecker)
        self.assertEqual(words_of(findings, IssueType.TYPO), ["متنن"])
        self.assertEqual(issues_of(findings, IssueType.TYPO)[0]["suggestions"], ["متن"])

    def test_unknown_word_accepted_by_spellchecker_is_not_a_typo(self):
        ref = make_ref(common="این یک است")
        spellchecker = FakeSpellChecker(valid_words=["متن"])
        self.assertEqual(check("این یک متن است", ref, spellchecker), [])

    def test_word_in_dictionary_is_not_a_typo(self):
        ref = make_ref(common="این", dictionary="واژه")
        self.assertEqual(check("این واژه", ref), [])

    def test_word_used_as_page_title_is_not_a_typo(self):
        ref = make_ref(common="این")
        self.assertEqual(check("این عجیبه", ref, title="عجیبه"), [])
        self.assertEqual(words_of(check("این عجیبه", ref, title="دیگر"), IssueType.TYPO),
                         ["عجیبه"])

    def test_word_that_is_a_wikipedia_title_is_not_a_typo(self):
        ref = make_ref(common="این", wiki_titles=frozenset(["تهران"]))
        self.assertEqual(check("این تهران", ref), [])

    def test_frequent_words_are_assumed_deliberate(self):
        ref = make_ref(common="این")
        self.assertEqual(words_of(check("این " + "نام " * 4, ref), IssueType.TYPO), ["نام"])
        self.assertEqual(check("این " + "نام " * 5, ref), [])

    def test_conjugated_verbs_are_not_typos(self):
        ref = make_ref(common="این", past_verbs_pattern="(رفت|گفت)")
        self.assertEqual(check("این گفتم رفتند", ref), [])

    def test_compound_of_known_words_is_not_a_typo(self):
        ref = make_ref(common="این کتاب خانه")
        self.assertEqual(check("این کتاب" + ZWNJ + "خانه", ref), [])

    def test_compound_with_an_unknown_part_is_a_typo(self):
        ref = make_ref(common="این کتاب")
        word = "کتاب" + ZWNJ + "قخانه"
        self.assertEqual(words_of(check("این " + word, ref), IssueType.TYPO), [word])

    def test_words_with_many_diacritics_are_not_checked(self):
        ref = make_ref(common="این")
        self.assertEqual(check("این سَلَامٌ", ref), [])

    def test_text_in_non_persian_scripts_and_templates_is_ignored(self):
        ref = make_ref(common="این")
        text = "این hello 123 {{قالب|پارامتر=مقدار}} [[پرونده:x.jpg]] http://example.org/ <ref>abc</ref>"
        self.assertEqual(check(text, ref), [])

    def test_nonstandard_word_in_page_title_is_not_reported(self):
        ref = make_ref(common="این")
        self.assertEqual(check("این ايران", ref, title="ايران"), [])


class TestFindUnknownWords(unittest.TestCase):

    KNOWN = frozenset(["کتاب", "خانه", "بزرگ"])

    def unknown(self, words, **kwargs):
        return proofread.find_unknown_words(words, self.KNOWN, **kwargs)

    def test_known_word(self):
        self.assertEqual(self.unknown(["کتاب"]), [])

    def test_unknown_word(self):
        self.assertEqual(self.unknown(["قلقل"]), ["قلقل"])

    def test_known_word_with_affixes(self):
        self.assertEqual(self.unknown(["کتاب" + ZWNJ + "ها", "کتابم", "بزرگتر"]), [])

    def test_unknown_word_with_affixes(self):
        self.assertEqual(self.unknown(["قلقل" + ZWNJ + "ها"]), ["قلقل" + ZWNJ + "ها"])

    def test_zwnj_inside_a_known_word_is_tolerated(self):
        self.assertEqual(self.unknown(["کت" + ZWNJ + "اب"]), [])

    def test_past_verbs(self):
        pattern = "(رفت|گفت)"
        self.assertEqual(self.unknown(["گفتم", "می" + ZWNJ + "رفتند", "نرفت"], past_verbs_pattern=pattern), [])
        # not entirely made of a verb
        self.assertEqual(self.unknown(["گفتارقق"], past_verbs_pattern=pattern), ["گفتارقق"])

    @unittest.expectedFailure
    def test_verb_endings_are_matched_longest_first(self):
        # Known limitation, kept as it was: "رفتیم" is رفت + یم, but the
        # alternation tries "ی" first and leaves a stray "م". Fix idea:
        # anchor the pattern (fullmatch) and order endings longest first.
        self.assertEqual(self.unknown(["رفتیم", "رفتید"], past_verbs_pattern="(رفت)"), [])

    def test_present_verbs(self):
        pattern = "(رو|گو)"
        self.assertEqual(self.unknown(["می" + ZWNJ + "رو", "بگو", "میروند"],
                                      present_verbs_pattern=pattern), [])

    def test_order_is_kept(self):
        self.assertEqual(self.unknown(["ب‌ب", "کتاب", "الف‌الف"]), ["ب‌ب", "الف‌الف"])


class TestCompounds(unittest.TestCase):
    REF = make_ref(common="کتاب", dictionary="کتاب خانه")

    def test_all_parts_known(self):
        self.assertTrue(proofread.is_compound_of_known_words("کتاب" + ZWNJ + "خانه", self.REF))

    def test_unknown_part(self):
        self.assertFalse(proofread.is_compound_of_known_words("کتاب" + ZWNJ + "قلقل", self.REF))

    def test_malformed_zwnj_use(self):
        for word in (ZWNJ + "کتاب", "کتاب" + ZWNJ, "کتاب" + ZWNJ + ZWNJ + "خانه", "کتاب"):
            self.assertFalse(proofread.is_compound_of_known_words(word, self.REF), repr(word))


class TestAffixes(unittest.TestCase):

    def test_remove_plural_and_superlative(self):
        self.assertEqual(proofread.remove_affixes("کتاب" + ZWNJ + "ها"), "کتاب")
        self.assertEqual(proofread.remove_affixes("بزرگتر"), "بزرگ")

    def test_word_without_affixes(self):
        self.assertEqual(proofread.remove_affixes("کتاب"), "کتاب")

    def test_prefix_is_removed(self):
        self.assertEqual(proofread.remove_affixes("بیکار").split("|")[0], "کار")


class TestSuggestSpacedConjunction(unittest.TestCase):

    def test_suggests_a_space_after_the_prefix(self):
        spellchecker = FakeSpellChecker(valid_words=["اندیشه", "فکر"])
        self.assertEqual(proofread.suggest_spaced_conjunction("بااندیشه", spellchecker), "با اندیشه")
        self.assertEqual(proofread.suggest_spaced_conjunction("درفکر", spellchecker), "در فکر")

    def test_valid_words_get_no_suggestion(self):
        spellchecker = FakeSpellChecker(valid_words=["بااندیشه", "اندیشه"])
        self.assertIsNone(proofread.suggest_spaced_conjunction("بااندیشه", spellchecker))

    def test_no_suggestion_if_the_rest_is_invalid(self):
        self.assertIsNone(proofread.suggest_spaced_conjunction("بااندیشه", FakeSpellChecker()))

    def test_no_suggestion_if_there_is_no_prefix(self):
        spellchecker = FakeSpellChecker(valid_words=["ندیشه"])
        self.assertIsNone(proofread.suggest_spaced_conjunction("ایندیشه", spellchecker))

    def test_typo_suggestions_include_the_spaced_form(self):
        ref = make_ref(common="این")
        spellchecker = FakeSpellChecker(valid_words=["اندیشه"], suggestions={"بااندیشه": ["x"]})
        findings = check("این بااندیشه", ref, spellchecker)
        self.assertEqual(findings[0]["suggestions"], ["x", "با اندیشه"])


# ---------------------------------------------------------------------------
# Pattern checks: honorifics, misspellings, slang, profanity
# ---------------------------------------------------------------------------

class TestListedWords(unittest.TestCase):

    def test_known_misspelling(self):
        ref = make_ref(common="این", known_misspellings={"غلطی": "درستی"})
        findings = check("این غلطی است", ref, FakeSpellChecker(["است"]))
        self.assertEqual(words_of(findings, IssueType.KNOWN_MISSPELLING), ["غلطی"])
        self.assertEqual(issues_of(findings, IssueType.KNOWN_MISSPELLING)[0]["suggestions"], ["درستی"])

    def test_known_misspelling_must_be_a_whole_word(self):
        ref = make_ref(common="این", known_misspellings={"غلطی": "درستی"})
        findings = check("این غلطیها", ref)
        self.assertEqual(issues_of(findings, IssueType.KNOWN_MISSPELLING), [])

    def test_known_misspelling_is_not_also_a_typo(self):
        ref = make_ref(common="این", known_misspellings={"غلطی": "درستی"})
        findings = check("این غلطی", ref)
        self.assertEqual(issues_of(findings, IssueType.TYPO), [])

    def test_known_misspelling_in_title_is_ignored(self):
        ref = make_ref(common="این", known_misspellings={"غلطی": "درستی"})
        self.assertEqual(check("این غلطی", ref, title="غلطی"), [])

    def test_forbidden_honorific(self):
        ref = make_ref(common="این", honorific_patterns=["حضرت"])
        findings = check("این حضرت", ref)
        self.assertEqual(words_of(findings, IssueType.FORBIDDEN_HONORIFIC), ["حضرت"])

    def test_honorific_inside_quotation_is_exempt(self):
        ref = make_ref(common="این", honorific_patterns=["حضرت"])
        self.assertEqual(check("این «حضرت» است", ref, FakeSpellChecker(["است"])), [])

    def test_text_without_listed_words(self):
        ref = make_ref(common="این متن", honorific_patterns=["حضرت"],
                       known_misspellings={"غلطی": "درستی"})
        self.assertEqual(check("این متن", ref), [])

    def test_slang(self):
        ref = make_ref(common="این", slang_patterns=["ببخشید"])
        findings = check("این ببخشید", ref, FakeSpellChecker(["ببخشید"]))
        self.assertEqual(words_of(findings, IssueType.INFORMAL_PHRASE), ["ببخشید"])
        # reported as slang only
        self.assertEqual(issues_of(findings, IssueType.TYPO), [])

    def test_slang_is_not_reported_as_typo_even_if_unknown(self):
        ref = make_ref(common="این", slang_patterns=["ببخشید"])
        findings = check("این ببخشید", ref)
        self.assertEqual(words_of(findings, IssueType.INFORMAL_PHRASE), ["ببخشید"])
        self.assertEqual(issues_of(findings, IssueType.TYPO), [])

    def test_profanity(self):
        ref = make_ref(common="این", profanity_patterns=["(بدکلمه)"])
        findings = check("این بدکلمه", ref, FakeSpellChecker())
        self.assertEqual(words_of(findings, IssueType.SUSPECTED_PROFANITY), ["بدکلمه"])

    def test_find_pattern_matches_dedupes_and_uses_spellchecker(self):
        spellchecker = FakeSpellChecker(suggestions={"عامیانه": ["محاوره"]})
        findings, words = proofread.find_pattern_matches(
            ["عامیانه"], IssueType.INFORMAL_PHRASE, "متن عامیانه و باز عامیانه", spellchecker)
        self.assertEqual(words, ["عامیانه"])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["suggestions"], ["محاوره"])

    def test_find_pattern_matches_without_match(self):
        findings, words = proofread.find_pattern_matches(["عامیانه"], IssueType.INFORMAL_PHRASE, "متن رسمی")
        self.assertEqual((findings, words), ([], []))


class TestBlacklistParsing(unittest.TestCase):

    def test_spelling_variants_arabic_letters(self):
        variants = proofread.spelling_variants("کیف", as_regex=False)
        self.assertIn("کيف", variants)   # ی -> ي
        self.assertIn("كیف", variants)   # ک -> ك
        self.assertIn("كيف", variants)   # both
        self.assertEqual(len(variants), 3)

    def test_spelling_variants_regex_form(self):
        variants = proofread.spelling_variants("کیف", as_regex=True)
        self.assertIn("[کك][یي]ف", variants)

    def test_spelling_variants_optional_character(self):
        self.assertEqual(proofread.spelling_variants("آقا?", as_regex=False), ["آقا", "آق"])

    def test_spelling_variants_nothing_to_vary(self):
        self.assertEqual(proofread.spelling_variants("نان", as_regex=True), [])

    def test_parse_blacklist(self):
        text = "\n".join([
            "== heading ==",
            "# a comment",
            "* حضرت",
            " غلطی || درستی",
            " کیف||کیف2",
            "not an entry",
        ])
        honorifics, misspellings = proofread.parse_blacklist(text)
        self.assertEqual(honorifics, ["حضرت"])
        self.assertEqual(misspellings["غلطی"], "درستی")
        self.assertEqual(misspellings["کیف"], "کیف2")
        # variants map to the same correction
        self.assertEqual(misspellings["كيف"], "کیف2")
        self.assertNotIn("not an entry", misspellings)
        self.assertNotIn("heading", " ".join(misspellings))

    def test_explicit_entries_win_over_generated_variants(self):
        _, misspellings = proofread.parse_blacklist(" کیف||الف\n كيف||ب\n")
        self.assertEqual(misspellings["كيف"], "ب")

    def test_load_ref_data_from_a_directory(self):
        files = {
            "user_provided_blacklist.txt": "* حضرت\n غلطی||درستی\n",
            "slang_regex.txt": "# comment\n*ببخشید\nnot slang\n",
            "user_provided_whitelist.txt": "* واژه\n",
            "most_word_dict.txt": "این\nمتن\n",
            "Persian_word_dict.txt": "کتاب\n",
            "wiki_titles_dict.txt": "تهران\n",
            "profanity_regex.txt": "(بد)\n",
            "verbs_past.txt": "(رفت)\n",
            "verbs_present.txt": "(رو)\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for name, content in files.items():
                (Path(directory) / name).write_text(content, encoding="utf-8")
            ref = proofread.load_ref_data(directory)
        self.assertEqual(ref.honorific_patterns, ["حضرت"])
        self.assertEqual(ref.known_misspellings["غلطی"], "درستی")
        self.assertEqual(ref.known_misspellings["غلطي"], "درستی")  # Arabic ي variant
        self.assertEqual(ref.slang_patterns, ["ببخشید"])
        self.assertTrue({"این", "متن", "واژه"} <= ref.common_words)
        self.assertIn("کتاب", ref.dictionary_words)
        self.assertIn("تهران", ref.wiki_titles)
        self.assertEqual(ref.profanity_patterns, ["(بد)"])
        self.assertEqual(ref.past_verbs_pattern, "(رفت)")
        self.assertEqual(ref.present_verbs_pattern, "(رو)")

    def test_static_wiki_text_replaces_wiki_based_files(self):
        ref = make_static_ref(blacklist=" غلطی||درستی\n", whitelist="* واژهٔ‌تازه\n")
        self.assertEqual(ref.known_misspellings["غلطی"], "درستی")
        self.assertEqual(len(ref.known_misspellings), 2)  # plus the Arabic ي variant
        self.assertIn("واژهٔ‌تازه", ref.common_words)
        self.assertIn("ایران", ref.common_words)  # other files are still the real ones
        self.assertGreater(len(ref.dictionary_words), 1000)

    def test_static_wiki_text_in_a_full_check(self):
        ref = make_static_ref(blacklist=" انها||آنها\n")
        findings = check("انها رفتند", ref, FakeSpellChecker(valid_words=["رفتند"]))
        self.assertEqual(words_of(findings, IssueType.KNOWN_MISSPELLING), ["انها"])

    def test_real_data_files_load(self):
        ref = proofread.load_ref_data()
        self.assertGreater(len(ref.common_words), 1000)
        self.assertGreater(len(ref.dictionary_words), 1000)
        self.assertIn("ایران", ref.common_words)
        self.assertNotIn("ايران", ref.common_words)
        # every entry of the blacklist also exists in its Arabic-letter form
        self.assertGreater(len(ref.known_misspellings), 100)
        self.assertTrue(all("[" not in key for key in ref.known_misspellings))


# ---------------------------------------------------------------------------
# Structure checks
# ---------------------------------------------------------------------------

class TestSyntaxChecks(unittest.TestCase):

    def errors(self, wikitext):
        return proofread.find_wikitext_syntax_errors(wikitext)[0]

    def test_balanced_wikitext_has_no_errors(self):
        self.assertEqual(self.errors("{{الگو|[[پیوند|متن]]}} متن"), [])

    def test_unclosed_template(self):
        self.assertEqual(self.errors("{{الگو"), ["{{"])

    def test_unopened_template(self):
        self.assertEqual(self.errors("الگو}}"), ["}}"])

    def test_unclosed_link(self):
        self.assertEqual(self.errors("[[پیوند"), ["[["])

    def test_unopened_link(self):
        self.assertEqual(self.errors("پیوند]]"), ["]]"])

    def test_unclosed_comment(self):
        self.assertEqual(len(self.errors("متن <!-- توضیح")), 1)

    def test_closed_comment_is_not_an_error(self):
        self.assertEqual(self.errors("متن <!-- توضیح --> متن"), [])

    def test_content_of_comments_and_nowiki_is_ignored(self):
        self.assertEqual(self.errors("<!-- {{ --> <nowiki>[[</nowiki>"), [])

    def test_template_parameter_in_article(self):
        errors = self.errors("متن {{{پارامتر}}}")
        self.assertEqual(len(errors), 1)
        self.assertIn("{{{", errors[0])

    def test_syntax_errors_are_reported_as_findings(self):
        findings = check("{{الگو")
        self.assertEqual(words_of(findings, IssueType.WIKITEXT_SYNTAX), ["{{"])
        self.assertNotIn("cleaned_word", findings[0])


class TestQuotationMarks(unittest.TestCase):

    def test_find_asymmetrical_quotation_marks(self):
        self.assertEqual(proofread.find_asymmetrical_quotation_marks(""), [])
        self.assertEqual(proofread.find_asymmetrical_quotation_marks("متن «درست»"), [])
        self.assertEqual(
            proofread.find_asymmetrical_quotation_marks("متن «نادرست"), ["«نادرست"]
        )
        self.assertEqual(
            proofread.find_asymmetrical_quotation_marks("متن «درست» و نادرست»"), [" و نادرست»"]
        )
        self.assertEqual(
            proofread.find_asymmetrical_quotation_marks(
                "متن «[[نادرست]] و «[[چهارم درست|درست]]»"
            ),
            ["«نادرست و "]
        )

        # special case: currently, not caught by the algorithm
        self.assertEqual(
            proofread.find_asymmetrical_quotation_marks(
                "متن نادرست» و «نادرست [[با پیوند]] و مخلفات"
            ),
            [],
        )

    def test_long_excerpts_are_shortened(self):
        result = proofread.find_asymmetrical_quotation_marks("«" + "الف" * 50)
        self.assertEqual(len(result[0]), 29)

    def test_unbalanced_quotation_is_a_finding(self):
        findings = check("«نادرست")
        self.assertEqual(words_of(findings, IssueType.MISSING_QUOTATION_MARK), ["«نادرست"])

    def test_balanced_quotation_is_not_a_finding(self):
        ref = make_ref(common="درست")
        self.assertEqual(check("«درست»", ref), [])


# ---------------------------------------------------------------------------
# Text extraction
# ---------------------------------------------------------------------------

class TestTextExtraction(unittest.TestCase):

    def test_extract_prose_keeps_persian_words(self):
        self.assertEqual(proofread.extract_prose("\nسلام دنیا\n").strip(), "سلام دنیا")

    def test_extract_prose_drops_markup_and_foreign_text(self):
        wikitext = "سلام {{الگو|x=1}} [[پیوند]] hello 123 http://a.org/x <ref>ref</ref> دنیا"
        words = proofread.extract_prose(wikitext).split()
        self.assertEqual(words, ["سلام", "دنیا"])

    def test_extract_prose_keeps_quotes_and_parentheses(self):
        prose = proofread.extract_prose("«نقل» (پرانتز)")
        self.assertIn("«نقل»", prose)
        self.assertIn("(پرانتز)", prose)

    def test_extract_prose_drops_arabic_template_sections(self):
        self.assertEqual(proofread.extract_prose("{{عربی}}نص عربي{{پایان عربی}} سلام").split(), ["سلام"])

    def test_find_vocalized_words(self):
        self.assertEqual(proofread.find_vocalized_words("سَلَامٌ ساده "), ["سلام"])

    def test_find_vocalized_words_ignores_lightly_vocalized_words(self):
        self.assertEqual(proofread.find_vocalized_words("کِتاب ساده "), [])

    def test_title_variants(self):
        variants = proofread.title_variants("کتاب" + ZWNJ + "خانه")
        for expected in ("کتاب" + ZWNJ + "خانه", "کتابخانه", "کتاب", "خانه",
                         "کتاب" + ZWNJ + "خانه" + ZWNJ + "ها", "کتاب" + ZWNJ + "خانهی"):
            self.assertIn(expected, variants)
        self.assertNotIn("غیرمرتبط", variants)

    def test_prepare_text_excludes_title_words_and_counts_words(self):
        prepared = proofread.prepare_text("الف ب ب پ", "(?!)", "الف")
        self.assertEqual(prepared.words, ["ب", "پ"])
        self.assertEqual(prepared.word_counts["ب"], 2)

    def test_prepare_text_words_are_sorted_and_unique(self):
        prepared = proofread.prepare_text("ج ب ج الف", "(?!)", "عنوان")
        self.assertEqual(prepared.words, sorted(set(prepared.words)))
        self.assertEqual(len(prepared.words), 3)


# ---------------------------------------------------------------------------
# Page-level behavior and output
# ---------------------------------------------------------------------------

class TestPageLevel(unittest.TestCase):

    def test_empty_page_is_an_error(self):
        result = proofread.find_issues("صفحه", " \n ", "", make_ref(), FakeSpellChecker())
        self.assertEqual(result, {"error": "the page couldn't be retrieved"})

    def test_discussion_pages_are_excluded(self):
        for title in ("ویکی‌پدیا:نظرخواهی/چیزی", "ویکی‌پدیا:قهوه‌خانه (فنی)",
                      "ویکی‌پدیا:تابلوی اعلانات", "ویکی‌پدیا:چیزی/زیرصفحه"):
            self.assertTrue(proofread.is_excluded_page(title), title)
            self.assertEqual(
                proofread.find_issues(title, "متن", "", make_ref(), FakeSpellChecker()),
                {"error": "not supposed to work on RfCs"})

    def test_ordinary_pages_and_test_pages_are_not_excluded(self):
        for title in ("ایران", "ویکی‌پدیا:اشتباه‌یاب", "ویکی‌پدیا:اشتباه‌یاب/تست",
                      "ویکی‌پدیا:اشتباه‌یاب/تمرین", "ویکی‌پدیا:اشتباه‌یاب/عیب‌یابی",
                      "پروندهٔ/نمونه"):
            self.assertFalse(proofread.is_excluded_page(title), title)

    def test_make_finding(self):
        self.assertEqual(
            proofread.make_finding(IssueType.TYPO, "الف", ["ب"], "ج"),
            {"type": 1, "word": "الف", "cleaned_word": "ج", "suggestions": ["ب"]})
        self.assertEqual(
            proofread.make_finding(IssueType.WIKITEXT_SYNTAX, "{{"),
            {"type": 3, "word": "{{", "suggestions": []})

    def test_findings_are_json_serializable(self):
        import json
        output = proofread.generate_output(check("سفير {{", make_ref()))
        self.assertIn("سفير", json.dumps(output, ensure_ascii=False))

    def test_generate_output_describes_all_issue_types(self):
        output = proofread.generate_output([])
        self.assertEqual(sorted(output["types"]), [str(i) for i in range(9)])
        for display in output["types"].values():
            self.assertEqual(sorted(display), ["autofix", "color", "syntax", "title"])
        self.assertEqual(output["types"]["4"]["title"], "نویسهٔ غیراستاندارد (نیازمند ابرابزار)")

    def test_results_are_sorted_by_word_within_each_type(self):
        ref = make_ref(common="این")
        findings = check("این پ ب الف", ref)
        self.assertEqual([f["word"] for f in issues_of(findings, IssueType.TYPO)], ["الف", "ب", "پ"])

    def test_ambiguous_links_are_reported(self):
        html = '<a href="" class="mw-disambig" title="شیر">شیر آب</a>'
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=["شیر (وسیله)|شیر"]):
            findings = proofread.find_issues("صفحه", "\nمتن\n", html, make_ref(), FakeSpellChecker())
        self.assertEqual(words_of(findings, IssueType.AMBIGUOUS_LINK), ["شیر"])
        self.assertEqual(issues_of(findings, IssueType.AMBIGUOUS_LINK)[0]["suggestions"], ["شیر (وسیله)|شیر"])

    def test_normal_links_are_not_ambiguous(self):
        html = '<a href="" title="شیر">شیر</a>'
        self.assertEqual(proofread.process_ambiguous_links(html), [])

    def test_same_ambiguous_link_is_reported_once(self):
        html = ('<a class="mw-disambig" title="شیر">الف</a> '
                '<a class="mw-disambig" title="شیر">ب</a>')
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=[]):
            self.assertEqual(len(proofread.process_ambiguous_links(html)), 1)

    def test_ambiguous_links_from_disambig_templates_are_ignored(self):
        html = ('<div class="x" role="note"> <a class="mw-disambig" title="شیر">الف</a> </div>')
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=[]):
            self.assertEqual(proofread.process_ambiguous_links(html), [])


class TestWikitextCleaning(unittest.TestCase):

    def test_clean_wikitext_piped_link(self):
        self.assertEqual(proofread.clean_wikitext("[[الف|ب]] ج"), "ب ج")

    def test_clean_wikitext_simple_link(self):
        self.assertEqual(proofread.clean_wikitext("[[الف]] ب"), "الف ب")

    def test_clean_wikitext_plain_text(self):
        self.assertEqual(proofread.clean_wikitext("الف ب"), "الف ب")


# ---------------------------------------------------------------------------
# Tests that need Wikipedia (opt in with RUN_NETWORK_TESTS=1)
# ---------------------------------------------------------------------------

@unittest.skipUnless(os.environ.get("RUN_NETWORK_TESTS"), "needs access to fa.wikipedia.org")
class TestNetwork(unittest.TestCase):

    def test_get_disambig_candidates(self):
        result = proofread.get_disambig_candidates("شیر")
        self.assertIn("خلیج شیر", result)
        self.assertIn("شیر (وسیله)|شیر", result)

    def test_process_ambiguous_links(self):
        html = '<a href="" class="mw-disambig" title="شیر">شیر آب</a>'
        res = proofread.process_ambiguous_links(html)
        self.assertEqual(res[0]["type"], 8)
        self.assertIn("خلیج شیر", res[0]["suggestions"])
        self.assertIn("شیر (وسیله)|شیر", res[0]["suggestions"])


if __name__ == "__main__":
    unittest.main()
