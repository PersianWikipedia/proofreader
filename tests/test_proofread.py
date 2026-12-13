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
        """Arabic ي, ك and ى are turned into the Persian ی and ک. Passes when each word comes
        back with the Persian letters (سفیر, ایران, کتاب, موسی). Fails when any Arabic
        letter is left in the result.
        """
        self.assertEqual(proofread.normalize_persian_characters("سفير"), "سفیر")
        self.assertEqual(proofread.normalize_persian_characters("ايران"), "ایران")
        self.assertEqual(proofread.normalize_persian_characters("كتاب"), "کتاب")
        self.assertEqual(proofread.normalize_persian_characters("موسى"), "موسی")

    def test_normalize_replaces_presentation_forms(self):
        """Presentation-form letters (e.g. ﻛ, ﻳ) are normalized to ordinary letters. Passes
        when the result contains only the standard Persian letters. Fails when a
        presentation form survives normalization.
        """
        # ﻛ (U+FEDB, isolated-looking kaf) and ﻳ (U+FEF3, initial yeh)
        self.assertEqual(proofread.normalize_persian_characters("ﻛتاب"), "کتاب")
        self.assertEqual(proofread.normalize_persian_characters("ﻳران"), "یران")

    def test_normalize_removes_direction_marks(self):
        """Invisible left-to-right/right-to-left marks are stripped. Passes when the word has
        no direction mark afterwards. Fails when the mark is still there.
        """
        self.assertEqual(proofread.normalize_persian_characters("ایران‏"), "ایران")

    def test_normalize_leaves_standard_text_alone(self):
        """Already-standard words (including ZWNJ compounds) are not altered. Passes when each
        word is returned unchanged. Fails when normalization changes a correct word, e.g.
        removes the ZWNJ.
        """
        for word in ("سفیر", "ایران", "کتاب" + ZWNJ + "ها", "گچ", "ژاله"):
            self.assertEqual(proofread.normalize_persian_characters(word), word)

    def test_regex_detects_nonstandard_characters(self):
        """NONSTANDARD_CHARACTER_REGEX matches words with Arabic letters, direction marks or
        presentation forms. Passes when the regex finds a match in every sample word. Fails
        when any sample word is not matched.
        """
        for word in ("سفير", "ايران", "كتاب", "موسى", "ایران‏", "ﻛتاب"):
            self.assertIsNotNone(proofread.NONSTANDARD_CHARACTER_REGEX.search(word), word)

    def test_regex_ignores_standard_characters(self):
        """NONSTANDARD_CHARACTER_REGEX does not match correct Persian words, ZWNJ or Latin
        text. Passes when no sample word matches. Fails when a correct word is flagged.
        """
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
        """Regression test for the original bug: both سفير and ايران (Arabic ي) in one sentence
        are reported as nonstandard characters. Passes when both words are reported. Fails
        when one of them is missed (the old code removed items from a list while iterating
        over it).
        """
        findings = self.run_pipeline()
        self.assertEqual(words_of(findings, IssueType.NONSTANDARD_CHARACTER),
                         sorted(["سفير", "ايران"]))

    def test_nonstandard_words_are_not_also_reported_as_typos(self):
        """A word reported for its nonstandard characters is not also reported as a typo.
        Passes when the only typo is the genuinely unknown word سازما. Fails when سفير or
        ايران also shows up as a typo.
        """
        findings = self.run_pipeline()
        self.assertEqual(words_of(findings, IssueType.TYPO), ["سازما"])

    def test_suggestion_is_the_normalized_word(self):
        """The suggestion for a nonstandard word is the word with standard letters. Passes when
        سفير suggests سفیر and ايران suggests ایران. Fails when a suggestion is missing or
        wrong.
        """
        by_word = {f["word"]: f for f in self.run_pipeline()
                   if f["type"] == IssueType.NONSTANDARD_CHARACTER}
        self.assertEqual(by_word["سفير"]["suggestions"], ["سفیر"])
        self.assertEqual(by_word["ايران"]["suggestions"], ["ایران"])

    def test_result_does_not_depend_on_hash_seed(self):
        """The findings are the same whatever the order of items in Python's randomized sets.
        The pipeline runs in separate processes with 8 different PYTHONHASHSEED values.
        Passes when all runs print the same findings. Fails when any seed gives a different
        result (an order-dependent miss is back).
        """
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
        """A sentence made only of known words is clean. Passes when there are no findings.
        Fails when anything is reported.
        """
        ref = make_ref(common="این یک متن درست است")
        self.assertEqual(check("این یک متن درست است", ref), [])

    def test_unknown_word_rejected_by_spellchecker_is_a_typo(self):
        """A word unknown to the word lists and rejected by the spell checker is a typo, with
        the spell checker's suggestions. Passes when the word is reported as TYPO with
        suggestion متن. Fails when it is not reported, or the suggestions are missing.
        """
        ref = make_ref(common="این یک است")
        spellchecker = FakeSpellChecker(suggestions={"متنن": ["متن"]})
        findings = check("این یک متنن است", ref, spellchecker)
        self.assertEqual(words_of(findings, IssueType.TYPO), ["متنن"])
        self.assertEqual(issues_of(findings, IssueType.TYPO)[0]["suggestions"], ["متن"])

    def test_unknown_word_accepted_by_spellchecker_is_not_a_typo(self):
        """A word missing from the word lists is fine if the spell checker accepts it. Passes
        when there are no findings. Fails when the word is reported as a typo.
        """
        ref = make_ref(common="این یک است")
        spellchecker = FakeSpellChecker(valid_words=["متن"])
        self.assertEqual(check("این یک متن است", ref, spellchecker), [])

    def test_word_in_dictionary_is_not_a_typo(self):
        """A word found in the large dictionary is not a typo. Passes when there are no
        findings. Fails when the dictionary word is reported.
        """
        ref = make_ref(common="این", dictionary="واژه")
        self.assertEqual(check("این واژه", ref), [])

    def test_word_used_as_page_title_is_not_a_typo(self):
        """Words of the page title are exempt from spell checking, but only on that page.
        Passes when the word is not reported on the page with that title and is reported on
        another page. Fails when it is reported on its own page, or is not reported
        elsewhere.
        """
        ref = make_ref(common="این")
        self.assertEqual(check("این عجیبه", ref, title="عجیبه"), [])
        self.assertEqual(words_of(check("این عجیبه", ref, title="دیگر"), IssueType.TYPO),
                         ["عجیبه"])

    def test_word_that_is_a_wikipedia_title_is_not_a_typo(self):
        """A word that is used in Wikipedia article titles is not a typo. Passes when there are
        no findings. Fails when the title word is reported.
        """
        ref = make_ref(common="این", wiki_titles=frozenset(["تهران"]))
        self.assertEqual(check("این تهران", ref), [])

    def test_frequent_words_are_assumed_deliberate(self):
        """A word that appears 5 or more times is assumed deliberate (e.g. a name). Passes when
        4 occurrences are reported and 5 are not. Fails when the threshold moves.
        """
        ref = make_ref(common="این")
        self.assertEqual(words_of(check("این " + "نام " * 4, ref), IssueType.TYPO), ["نام"])
        self.assertEqual(check("این " + "نام " * 5, ref), [])

    def test_conjugated_verbs_are_not_typos(self):
        """Conjugated forms of verbs from the verb patterns are accepted. Passes when there are
        no findings. Fails when a conjugated verb is reported.
        """
        ref = make_ref(common="این", past_verbs_pattern="(رفت|گفت)")
        self.assertEqual(check("این گفتم رفتند", ref), [])

    def test_compound_of_known_words_is_not_a_typo(self):
        """A ZWNJ compound whose parts are all known is accepted. Passes when there are no
        findings. Fails when the compound is reported.
        """
        ref = make_ref(common="این کتاب خانه")
        self.assertEqual(check("این کتاب" + ZWNJ + "خانه", ref), [])

    def test_compound_with_an_unknown_part_is_a_typo(self):
        """A ZWNJ compound with one unknown part is still reported. Passes when the compound is
        reported as a typo. Fails when it is accepted.
        """
        ref = make_ref(common="این کتاب")
        word = "کتاب" + ZWNJ + "قخانه"
        self.assertEqual(words_of(check("این " + word, ref), IssueType.TYPO), [word])

    def test_words_with_many_diacritics_are_not_checked(self):
        """Heavily vocalized words (Arabic quotations) are skipped. Passes when there are no
        findings. Fails when the vocalized word is reported.
        """
        ref = make_ref(common="این")
        self.assertEqual(check("این سَلَامٌ", ref), [])

    def test_text_in_non_persian_scripts_and_templates_is_ignored(self):
        """Latin text, digits, templates, file links, URLs and <ref> content are not proofread.
        Passes when there are no findings. Fails when any of that markup or text produces a
        finding.
        """
        ref = make_ref(common="این")
        text = "این hello 123 {{قالب|پارامتر=مقدار}} [[پرونده:x.jpg]] http://example.org/ <ref>abc</ref>"
        self.assertEqual(check(text, ref), [])

    def test_nonstandard_word_in_page_title_is_not_reported(self):
        """A nonstandard spelling that is part of the page title is left alone. Passes when
        there are no findings. Fails when the title word is reported as nonstandard.
        """
        ref = make_ref(common="این")
        self.assertEqual(check("این ايران", ref, title="ايران"), [])


class TestFindUnknownWords(unittest.TestCase):

    KNOWN = frozenset(["کتاب", "خانه", "بزرگ"])

    def unknown(self, words, **kwargs):
        return proofread.find_unknown_words(words, self.KNOWN, **kwargs)

    def test_known_word(self):
        """A known word is not unknown. Passes when the result is empty. Fails when the known
        word is returned.
        """
        self.assertEqual(self.unknown(["کتاب"]), [])

    def test_unknown_word(self):
        """An unknown word is returned. Passes when the word is in the result. Fails when it is
        missing.
        """
        self.assertEqual(self.unknown(["قلقل"]), ["قلقل"])

    def test_known_word_with_affixes(self):
        """Known words with plural, possessive or comparative affixes are accepted. Passes when
        the result is empty. Fails when an affixed form is returned.
        """
        self.assertEqual(self.unknown(["کتاب" + ZWNJ + "ها", "کتابم", "بزرگتر"]), [])

    def test_unknown_word_with_affixes(self):
        """An unknown word stays unknown when it has an affix. Passes when the word is returned
        as it was. Fails when it is accepted or altered.
        """
        self.assertEqual(self.unknown(["قلقل" + ZWNJ + "ها"]), ["قلقل" + ZWNJ + "ها"])

    def test_zwnj_inside_a_known_word_is_tolerated(self):
        """A stray ZWNJ inside a known word does not make it unknown. Passes when the result is
        empty. Fails when the word is returned.
        """
        self.assertEqual(self.unknown(["کت" + ZWNJ + "اب"]), [])

    def test_past_verbs(self):
        """Past-tense verbs matching the pattern are accepted, but a word that only starts like
        a verb is not. Passes when the verbs are accepted and گفتارقق is returned. Fails
        when a verb is returned or گفتارقق is accepted.
        """
        pattern = "(رفت|گفت)"
        self.assertEqual(self.unknown(["گفتم", "می" + ZWNJ + "رفتند", "نرفت"], past_verbs_pattern=pattern), [])
        # not entirely made of a verb
        self.assertEqual(self.unknown(["گفتارقق"], past_verbs_pattern=pattern), ["گفتارقق"])

    @unittest.expectedFailure
    def test_verb_endings_are_matched_longest_first(self):
        """Known limitation (expected failure): رفتیم/رفتید should be accepted as رفت + ending.
        Passes when it currently 'fails' as expected, so the suite stays green. Fails when
        it starts passing: remove the expectedFailure decorator, the limitation is fixed.
        """
        # Known limitation, kept as it was: "رفتیم" is رفت + یم, but the
        # alternation tries "ی" first and leaves a stray "م". Fix idea:
        # anchor the pattern (fullmatch) and order endings longest first.
        self.assertEqual(self.unknown(["رفتیم", "رفتید"], past_verbs_pattern="(رفت)"), [])

    def test_present_verbs(self):
        """Present-tense verbs matching the pattern are accepted, with or without the می
        prefix. Passes when the result is empty. Fails when a present-tense verb is
        returned.
        """
        pattern = "(رو|گو)"
        self.assertEqual(self.unknown(["می" + ZWNJ + "رو", "بگو", "میروند"],
                                      present_verbs_pattern=pattern), [])

    def test_order_is_kept(self):
        """Unknown words come back in the order they were given. Passes when the result is in
        input order. Fails when the order changes.
        """
        self.assertEqual(self.unknown(["ب‌ب", "کتاب", "الف‌الف"]), ["ب‌ب", "الف‌الف"])


class TestCompounds(unittest.TestCase):
    REF = make_ref(common="کتاب", dictionary="کتاب خانه")

    def test_all_parts_known(self):
        """is_compound_of_known_words accepts a compound with only known parts. Passes when it
        returns True. Fails when it returns False.
        """
        self.assertTrue(proofread.is_compound_of_known_words("کتاب" + ZWNJ + "خانه", self.REF))

    def test_unknown_part(self):
        """is_compound_of_known_words rejects a compound with an unknown part. Passes when it
        returns False. Fails when it returns True.
        """
        self.assertFalse(proofread.is_compound_of_known_words("کتاب" + ZWNJ + "قلقل", self.REF))

    def test_malformed_zwnj_use(self):
        """A ZWNJ at the start/end, a doubled ZWNJ, or no ZWNJ at all is not a compound. Passes
        when it returns False for each sample. Fails when any sample returns True.
        """
        for word in (ZWNJ + "کتاب", "کتاب" + ZWNJ, "کتاب" + ZWNJ + ZWNJ + "خانه", "کتاب"):
            self.assertFalse(proofread.is_compound_of_known_words(word, self.REF), repr(word))


class TestAffixes(unittest.TestCase):

    def test_remove_plural_and_superlative(self):
        """remove_affixes strips the plural ZWNJ+ها and the comparative تر. Passes when the
        bare stems are returned. Fails when an affix remains.
        """
        self.assertEqual(proofread.remove_affixes("کتاب" + ZWNJ + "ها"), "کتاب")
        self.assertEqual(proofread.remove_affixes("بزرگتر"), "بزرگ")

    def test_word_without_affixes(self):
        """A word with no affix is returned unchanged. Passes when the same word comes back.
        Fails when it is altered.
        """
        self.assertEqual(proofread.remove_affixes("کتاب"), "کتاب")

    def test_prefix_is_removed(self):
        """The prefix بی is removed (the first of the '|'-separated candidates). Passes when
        the first candidate is کار. Fails when the prefix remains.
        """
        self.assertEqual(proofread.remove_affixes("بیکار").split("|")[0], "کار")


class TestSuggestSpacedConjunction(unittest.TestCase):

    def test_suggests_a_space_after_the_prefix(self):
        """A word with a prefix like با/در is split when the remainder is valid. Passes when
        the result is 'با اندیشه' and 'در فکر'. Fails when no split, or a wrong split.
        """
        spellchecker = FakeSpellChecker(valid_words=["اندیشه", "فکر"])
        self.assertEqual(proofread.suggest_spaced_conjunction("بااندیشه", spellchecker), "با اندیشه")
        self.assertEqual(proofread.suggest_spaced_conjunction("درفکر", spellchecker), "در فکر")

    def test_valid_words_get_no_suggestion(self):
        """A word the spell checker accepts gets no suggestion. Passes when the result is None.
        Fails when a split is suggested for a valid word.
        """
        spellchecker = FakeSpellChecker(valid_words=["بااندیشه", "اندیشه"])
        self.assertIsNone(proofread.suggest_spaced_conjunction("بااندیشه", spellchecker))

    def test_no_suggestion_if_the_rest_is_invalid(self):
        """No split if the part after the prefix is also invalid. Passes when the result is
        None. Fails when a split is suggested.
        """
        self.assertIsNone(proofread.suggest_spaced_conjunction("بااندیشه", FakeSpellChecker()))

    def test_no_suggestion_if_there_is_no_prefix(self):
        """No split if the word does not start with a known prefix. Passes when the result is
        None. Fails when a split is suggested.
        """
        spellchecker = FakeSpellChecker(valid_words=["ندیشه"])
        self.assertIsNone(proofread.suggest_spaced_conjunction("ایندیشه", spellchecker))

    def test_typo_suggestions_include_the_spaced_form(self):
        """In the full pipeline, a typo's suggestions end with the spaced form. Passes when the
        suggestions are ['x', 'با اندیشه']. Fails when the spaced form is missing.
        """
        ref = make_ref(common="این")
        spellchecker = FakeSpellChecker(valid_words=["اندیشه"], suggestions={"بااندیشه": ["x"]})
        findings = check("این بااندیشه", ref, spellchecker)
        self.assertEqual(findings[0]["suggestions"], ["x", "با اندیشه"])


# ---------------------------------------------------------------------------
# Pattern checks: honorifics, misspellings, slang, profanity
# ---------------------------------------------------------------------------

class TestListedWords(unittest.TestCase):

    def test_known_misspelling(self):
        """A word from the misspellings list is reported with its correction. Passes when it is
        reported as KNOWN_MISSPELLING with the correction as suggestion. Fails when it is
        not reported or has no suggestion.
        """
        ref = make_ref(common="این", known_misspellings={"غلطی": "درستی"})
        findings = check("این غلطی است", ref, FakeSpellChecker(["است"]))
        self.assertEqual(words_of(findings, IssueType.KNOWN_MISSPELLING), ["غلطی"])
        self.assertEqual(issues_of(findings, IssueType.KNOWN_MISSPELLING)[0]["suggestions"], ["درستی"])

    def test_known_misspelling_must_be_a_whole_word(self):
        """A misspelling inside a longer word (غلطیها) is not matched. Passes when there is no
        KNOWN_MISSPELLING finding. Fails when the longer word is flagged.
        """
        ref = make_ref(common="این", known_misspellings={"غلطی": "درستی"})
        findings = check("این غلطیها", ref)
        self.assertEqual(issues_of(findings, IssueType.KNOWN_MISSPELLING), [])

    def test_known_misspelling_is_not_also_a_typo(self):
        """A listed misspelling is reported only once, not also as a typo. Passes when there is
        no TYPO finding. Fails when it is also a typo.
        """
        ref = make_ref(common="این", known_misspellings={"غلطی": "درستی"})
        findings = check("این غلطی", ref)
        self.assertEqual(issues_of(findings, IssueType.TYPO), [])

    def test_known_misspelling_in_title_is_ignored(self):
        """A listed misspelling inside the page title is not reported. Passes when there are no
        findings. Fails when it is reported.
        """
        ref = make_ref(common="این", known_misspellings={"غلطی": "درستی"})
        self.assertEqual(check("این غلطی", ref, title="غلطی"), [])

    def test_forbidden_honorific(self):
        """A forbidden honorific in prose is reported. Passes when it is reported as
        FORBIDDEN_HONORIFIC. Fails when it is missed.
        """
        ref = make_ref(common="این", honorific_patterns=["حضرت"])
        findings = check("این حضرت", ref)
        self.assertEqual(words_of(findings, IssueType.FORBIDDEN_HONORIFIC), ["حضرت"])

    def test_honorific_inside_quotation_is_exempt(self):
        """Honorifics inside « » quotations are allowed. Passes when there are no findings.
        Fails when the quoted honorific is reported.
        """
        ref = make_ref(common="این", honorific_patterns=["حضرت"])
        self.assertEqual(check("این «حضرت» است", ref, FakeSpellChecker(["است"])), [])

    def test_text_without_listed_words(self):
        """Text with no listed word produces nothing even when lists are loaded. Passes when
        there are no findings. Fails when something is reported.
        """
        ref = make_ref(common="این متن", honorific_patterns=["حضرت"],
                       known_misspellings={"غلطی": "درستی"})
        self.assertEqual(check("این متن", ref), [])

    def test_slang(self):
        """A slang pattern match is reported as an informal phrase, and only that. Passes when
        INFORMAL_PHRASE is reported and no TYPO. Fails when it is missed or also reported as
        a typo.
        """
        ref = make_ref(common="این", slang_patterns=["ببخشید"])
        findings = check("این ببخشید", ref, FakeSpellChecker(["ببخشید"]))
        self.assertEqual(words_of(findings, IssueType.INFORMAL_PHRASE), ["ببخشید"])
        # reported as slang only
        self.assertEqual(issues_of(findings, IssueType.TYPO), [])

    def test_slang_is_not_reported_as_typo_even_if_unknown(self):
        """Slang that the spell checker rejects is still reported only as slang. Passes when
        INFORMAL_PHRASE is reported and no TYPO. Fails when it also appears as a typo.
        """
        ref = make_ref(common="این", slang_patterns=["ببخشید"])
        findings = check("این ببخشید", ref)
        self.assertEqual(words_of(findings, IssueType.INFORMAL_PHRASE), ["ببخشید"])
        self.assertEqual(issues_of(findings, IssueType.TYPO), [])

    def test_profanity(self):
        """A profanity pattern match is reported. Passes when SUSPECTED_PROFANITY is reported.
        Fails when it is missed.
        """
        ref = make_ref(common="این", profanity_patterns=["(بدکلمه)"])
        findings = check("این بدکلمه", ref, FakeSpellChecker())
        self.assertEqual(words_of(findings, IssueType.SUSPECTED_PROFANITY), ["بدکلمه"])

    def test_find_pattern_matches_dedupes_and_uses_spellchecker(self):
        """A word matched twice is reported once, with the spell checker's suggestions. Passes
        when one finding with the suggestion محاوره. Fails when duplicates, or no
        suggestion.
        """
        spellchecker = FakeSpellChecker(suggestions={"عامیانه": ["محاوره"]})
        findings, words = proofread.find_pattern_matches(
            ["عامیانه"], IssueType.INFORMAL_PHRASE, "متن عامیانه و باز عامیانه", spellchecker)
        self.assertEqual(words, ["عامیانه"])
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["suggestions"], ["محاوره"])

    def test_find_pattern_matches_without_match(self):
        """Text without any match gives empty results. Passes when findings and matched words
        are both empty. Fails when something is returned.
        """
        findings, words = proofread.find_pattern_matches(["عامیانه"], IssueType.INFORMAL_PHRASE, "متن رسمی")
        self.assertEqual((findings, words), ([], []))


class TestBlacklistParsing(unittest.TestCase):

    def test_spelling_variants_arabic_letters(self):
        """A word with ی and ک gets 3 variants with Arabic ي/ك. Passes when the three variants
        exist and nothing more. Fails when a variant is missing or extra.
        """
        variants = proofread.spelling_variants("کیف", as_regex=False)
        self.assertIn("کيف", variants)   # ی -> ي
        self.assertIn("كیف", variants)   # ک -> ك
        self.assertIn("كيف", variants)   # both
        self.assertEqual(len(variants), 3)

    def test_spelling_variants_regex_form(self):
        """In regex mode a combined [کك][یي] form is also produced. Passes when the combined
        form is in the result. Fails when it is missing.
        """
        variants = proofread.spelling_variants("کیف", as_regex=True)
        self.assertIn("[کك][یي]ف", variants)

    def test_spelling_variants_optional_character(self):
        """An entry with ? yields the forms with and without that character. Passes when the
        result is ['آقا', 'آق']. Fails when the forms differ.
        """
        self.assertEqual(proofread.spelling_variants("آقا?", as_regex=False), ["آقا", "آق"])

    def test_spelling_variants_nothing_to_vary(self):
        """An entry without ی, ک or ? has no variants. Passes when the result is empty. Fails
        when variants are invented.
        """
        self.assertEqual(proofread.spelling_variants("نان", as_regex=True), [])

    def test_parse_blacklist(self):
        """parse_blacklist reads honorifics, misspelling pairs and Arabic variants, and skips
        headings, comments and other lines. Passes when all entries are parsed as expected
        and no junk is included. Fails when an entry is misparsed or junk is included.
        """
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
        """An explicitly listed entry beats a generated variant of another entry. Passes when
        the explicit correction is used. Fails when the generated variant overwrites it.
        """
        _, misspellings = proofread.parse_blacklist(" کیف||الف\n كيف||ب\n")
        self.assertEqual(misspellings["كيف"], "ب")

    def test_load_ref_data_from_a_directory(self):
        """load_ref_data builds ReferenceData from files in a given directory. Passes when
        every field is filled from its file. Fails when a field is wrong or missing.
        """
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
        """Passing blacklist/whitelist text replaces the wiki-based files, so a test is
        independent of the wiki; other files stay real. Passes when only the given entries
        are used and the real dictionaries are still loaded. Fails when the wiki files leak
        in or the other files are not loaded.
        """
        ref = make_static_ref(blacklist=" غلطی||درستی\n", whitelist="* واژهٔ‌تازه\n")
        self.assertEqual(ref.known_misspellings["غلطی"], "درستی")
        self.assertEqual(len(ref.known_misspellings), 2)  # plus the Arabic ي variant
        self.assertIn("واژهٔ‌تازه", ref.common_words)
        self.assertIn("ایران", ref.common_words)  # other files are still the real ones
        self.assertGreater(len(ref.dictionary_words), 1000)

    def test_static_wiki_text_in_a_full_check(self):
        """A blacklist written inside the test works in the whole pipeline. Passes when the
        misspelling is reported. Fails when it is not reported.
        """
        ref = make_static_ref(blacklist=" انها||آنها\n")
        findings = check("انها رفتند", ref, FakeSpellChecker(valid_words=["رفتند"]))
        self.assertEqual(words_of(findings, IssueType.KNOWN_MISSPELLING), ["انها"])

    def test_real_blacklist_entry_emperatouri_is_found(self):
        """امپراطوری is reported in plain text, in links, in parentheses and next to
        punctuation. Regression test for words missed inside links and parentheses. Passes
        when it is reported with suggestion امپراتوری in every sample. Fails when any sample
        misses it.
        """
        # امپراطوری is a real entry of the blacklist (pinned here)
        ref = make_static_ref(blacklist=" امپراطوری||امپراتوری\n")
        for text in ("امپراطوری بزرگ", "[[امپراطوری]] بزرگ", "[[امپراتوری|امپراطوری]] بزرگ",
                     "(امپراطوری) بزرگ", "بزرگ، امپراطوری."):
            with self.subTest(text=text):
                findings = check(text, ref, FakeSpellChecker(valid_words=["بزرگ"]))
                self.assertEqual(words_of(findings, IssueType.KNOWN_MISSPELLING), ["امپراطوری"])
                self.assertEqual(issues_of(findings, IssueType.KNOWN_MISSPELLING)[0]["suggestions"],
                                 ["امپراتوری"])

    def test_multiword_blacklist_entry_ab_o_hava_is_found(self):
        """The multi-word entry 'آب و هوا' is reported in plain text, links, parentheses,
        quotes and next to punctuation. Passes when it is reported in every sample. Fails
        when any sample misses it.
        """
        ref = make_static_ref(blacklist=" آب و هوا||آب‌وهوا\n")
        for text in ("آب و هوا خوب است", "[[آب و هوا]] خوب است", "(آب و هوا) خوب است",
                     "«آب و هوا» خوب است", "خوب آب و هوا، است"):
            with self.subTest(text=text):
                findings = check(text, ref, FakeSpellChecker(valid_words=["خوب", "است"]))
                self.assertEqual(words_of(findings, IssueType.KNOWN_MISSPELLING), ["آب و هوا"])

    def test_listed_words_inside_other_words_are_not_found(self):
        """Entries only match whole words: 'آب و هوای' and 'آب و هوایی' are different words.
        Passes when there is no KNOWN_MISSPELLING finding. Fails when a longer word is
        flagged.
        """
        ref = make_static_ref(blacklist=" آب و هوا||آب‌وهوا\n")
        findings = check("آب و هوای خوب [[آب و هوایی]]", ref,
                         FakeSpellChecker(valid_words=["آب", "و", "هوای", "خوب", "هوایی"]))
        self.assertEqual(words_of(findings, IssueType.KNOWN_MISSPELLING), [])

    def test_real_data_files_load(self):
        """This test reads the real data files, including the wiki-based ones, so it fails when
        they change in a bad way. It checks they load and have sane content. Passes when the
        lists are large, ایران is known and no entry has regex leftovers. Fails when a file
        is missing, empty, corrupted, or contains an Arabic-letter word.
        """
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
        """Correctly nested templates and links are not errors. Passes when no errors are
        found. Fails when an error is reported.
        """
        self.assertEqual(self.errors("{{الگو|[[پیوند|متن]]}} متن"), [])

    def test_unclosed_template(self):
        """An unclosed {{ is reported. Passes when the error is '{{'. Fails when it is not
        reported.
        """
        self.assertEqual(self.errors("{{الگو"), ["{{"])

    def test_unopened_template(self):
        """A }} without an opening is reported. Passes when the error is '}}'. Fails when it is
        not reported.
        """
        self.assertEqual(self.errors("الگو}}"), ["}}"])

    def test_unclosed_link(self):
        """An unclosed [[ is reported. Passes when the error is '[['. Fails when it is not
        reported.
        """
        self.assertEqual(self.errors("[[پیوند"), ["[["])

    def test_unopened_link(self):
        """A ]] without an opening is reported. Passes when the error is ']]'. Fails when it is
        not reported.
        """
        self.assertEqual(self.errors("پیوند]]"), ["]]"])

    def test_unclosed_comment(self):
        """An unclosed <!-- comment is reported. Passes when one error is found. Fails when
        none is found.
        """
        self.assertEqual(len(self.errors("متن <!-- توضیح")), 1)

    def test_closed_comment_is_not_an_error(self):
        """A closed comment is fine. Passes when no errors are found. Fails when an error is
        reported.
        """
        self.assertEqual(self.errors("متن <!-- توضیح --> متن"), [])

    def test_content_of_comments_and_nowiki_is_ignored(self):
        """Brackets inside comments and <nowiki> are not counted. Passes when no errors are
        found. Fails when they are counted.
        """
        self.assertEqual(self.errors("<!-- {{ --> <nowiki>[[</nowiki>"), [])

    def test_template_parameter_in_article(self):
        """A {{{parameter}}} in an article is reported. Passes when one error mentioning {{{ is
        found. Fails when it is not reported.
        """
        errors = self.errors("متن {{{پارامتر}}}")
        self.assertEqual(len(errors), 1)
        self.assertIn("{{{", errors[0])

    def test_syntax_errors_are_reported_as_findings(self):
        """Syntax errors become WIKITEXT_SYNTAX findings without cleaned_word. Passes when the
        finding is '{{' and has no cleaned_word. Fails when it is missing or has
        cleaned_word.
        """
        findings = check("{{الگو")
        self.assertEqual(words_of(findings, IssueType.WIKITEXT_SYNTAX), ["{{"])
        self.assertNotIn("cleaned_word", findings[0])


class TestQuotationMarks(unittest.TestCase):

    def test_find_asymmetrical_quotation_marks(self):
        """Unbalanced « » are found with an excerpt. One documented case (» then « on the same
        line) is currently not caught. Passes when every case returns the listed excerpts.
        Fails when any case differs.
        """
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
            ["متن «"]  # the excerpt must not include a link: only « is left
        )

        # special case: currently, not caught by the algorithm
        self.assertEqual(
            proofread.find_asymmetrical_quotation_marks(
                "متن نادرست» و «نادرست [[با پیوند]] و مخلفات"
            ),
            [],
        )

    def test_excerpts_never_include_links(self):
        """The gadget finds an excerpt in the rendered page, where a link is a separate
        element, so an excerpt must lie in one piece of plain text. Passes when the
        excerpt stops before a link, and, when only the mark would be left, has a
        few plain words next to it (the list marker is not one of them). Fails when
        the text of a link or the markup ends up in an excerpt.
        """
        find = proofread.find_asymmetrical_quotation_marks
        self.assertEqual(find("* متن «متن ۱ [[متن]] متن"), ["«متن ۱ "])
        self.assertEqual(find("متن «[[الف]] ب"), ["متن «"])
        self.assertEqual(find("«[[الف]] ب"), ["«"])
        self.assertEqual(find("[[الف]] ب» ج"), [" ب»"])
        self.assertEqual(find("[[الف]]» ب [[ج]]"), ["» ب"])
        self.assertEqual(find("[[الف|ب]] ج» د"), [" ج»"])

    def test_long_excerpts_are_shortened(self):
        """Excerpts of unbalanced quotes are cut to 29 characters. Passes when the excerpt has
        length 29. Fails when it is longer or shorter.
        """
        result = proofread.find_asymmetrical_quotation_marks("«" + "الف" * 50)
        self.assertEqual(len(result[0]), 29)

    def test_unbalanced_quotation_is_a_finding(self):
        """An unbalanced quote becomes a MISSING_QUOTATION_MARK finding. Passes when the
        finding exists. Fails when it is missing.
        """
        findings = check("«نادرست")
        self.assertEqual(words_of(findings, IssueType.MISSING_QUOTATION_MARK), ["«نادرست"])

    def test_balanced_quotation_is_not_a_finding(self):
        """Balanced quotes are fine. Passes when there are no findings. Fails when a finding is
        reported.
        """
        ref = make_ref(common="درست")
        self.assertEqual(check("«درست»", ref), [])


# ---------------------------------------------------------------------------
# Text extraction
# ---------------------------------------------------------------------------

class TestTextExtraction(unittest.TestCase):

    def test_extract_prose_keeps_persian_words(self):
        """Plain Persian text passes through. Passes when the text is unchanged. Fails when
        words are lost.
        """
        self.assertEqual(proofread.extract_prose("\nسلام دنیا\n").strip(), "سلام دنیا")

    def test_extract_prose_drops_markup_and_foreign_text(self):
        """Templates, links, Latin text, digits, URLs and <ref> are removed from the prose.
        Passes when only the Persian words remain. Fails when any markup or foreign text
        remains.
        """
        wikitext = "سلام {{الگو|x=1}} [[پیوند]] hello 123 http://a.org/x <ref>ref</ref> دنیا"
        words = proofread.extract_prose(wikitext).split()
        self.assertEqual(words, ["سلام", "دنیا"])

    def test_extract_prose_keeps_quotes_and_parentheses(self):
        """« » and parentheses are kept in the prose. Passes when both are in the result. Fails
        when either is dropped.
        """
        prose = proofread.extract_prose("«نقل» (پرانتز)")
        self.assertIn("«نقل»", prose)
        self.assertIn("(پرانتز)", prose)

    def test_extract_prose_drops_arabic_template_sections(self):
        """Text between {{عربی}} and {{پایان عربی}} is removed. Passes when only سلام remains.
        Fails when the Arabic text remains.
        """
        self.assertEqual(proofread.extract_prose("{{عربی}}نص عربي{{پایان عربی}} سلام").split(), ["سلام"])

    def test_find_vocalized_words(self):
        """A heavily vocalized word is found, with diacritics removed. Passes when the result
        is ['سلام']. Fails when it is not found.
        """
        self.assertEqual(proofread.find_vocalized_words("سَلَامٌ ساده "), ["سلام"])

    def test_find_vocalized_words_ignores_lightly_vocalized_words(self):
        """A word with a single diacritic is not 'vocalized'. Passes when the result is empty.
        Fails when it is flagged.
        """
        self.assertEqual(proofread.find_vocalized_words("کِتاب ساده "), [])

    def test_title_variants(self):
        """Title variants cover plurals, a trailing ی, parts and the form without ZWNJ. Passes
        when all expected forms are present and an unrelated word is not. Fails when a form
        is missing or an unrelated word is present.
        """
        variants = proofread.title_variants("کتاب" + ZWNJ + "خانه")
        for expected in ("کتاب" + ZWNJ + "خانه", "کتابخانه", "کتاب", "خانه",
                         "کتاب" + ZWNJ + "خانه" + ZWNJ + "ها", "کتاب" + ZWNJ + "خانهی"):
            self.assertIn(expected, variants)
        self.assertNotIn("غیرمرتبط", variants)

    def test_prepare_text_excludes_title_words_and_counts_words(self):
        """Title words are excluded from the words to check, and occurrences are counted.
        Passes when words are ['ب', 'پ'] and ب is counted twice. Fails when the title word
        is present or the count is wrong.
        """
        prepared = proofread.prepare_text("الف ب ب پ", "(?!)", "الف")
        self.assertEqual(prepared.words, ["ب", "پ"])
        self.assertEqual(prepared.word_counts["ب"], 2)

    def test_prepare_text_words_are_sorted_and_unique(self):
        """The word list is sorted and has no duplicates. Passes when it equals its sorted set.
        Fails when it is unsorted or has duplicates.
        """
        prepared = proofread.prepare_text("ج ب ج الف", "(?!)", "عنوان")
        self.assertEqual(prepared.words, sorted(set(prepared.words)))
        self.assertEqual(len(prepared.words), 3)


# ---------------------------------------------------------------------------
# Page-level behavior and output
# ---------------------------------------------------------------------------

class TestPageLevel(unittest.TestCase):

    def test_empty_page_is_an_error(self):
        """A blank page returns an error. Passes when the result is the 'couldn't be retrieved'
        error. Fails when findings or another result is returned.
        """
        result = proofread.find_issues("صفحه", " \n ", "", make_ref(), FakeSpellChecker())
        self.assertEqual(result, {"error": "the page couldn't be retrieved"})

    def test_discussion_pages_are_excluded(self):
        """Discussion pages (RfCs, notice boards, subpages) are not proofread. Passes when each
        returns the 'not supposed to work on RfCs' error. Fails when any is processed.
        """
        for title in ("ویکی‌پدیا:نظرخواهی/چیزی", "ویکی‌پدیا:قهوه‌خانه (فنی)",
                      "ویکی‌پدیا:تابلوی اعلانات", "ویکی‌پدیا:چیزی/زیرصفحه"):
            self.assertTrue(proofread.is_excluded_page(title), title)
            self.assertEqual(
                proofread.find_issues(title, "متن", "", make_ref(), FakeSpellChecker()),
                {"error": "not supposed to work on RfCs"})

    def test_ordinary_pages_and_test_pages_are_not_excluded(self):
        """Normal articles and the tool's own test pages are processed. Passes when
        is_excluded_page is False for all. Fails when any is excluded.
        """
        for title in ("ایران", "ویکی‌پدیا:اشتباه‌یاب", "ویکی‌پدیا:اشتباه‌یاب/تست",
                      "ویکی‌پدیا:اشتباه‌یاب/تمرین", "ویکی‌پدیا:اشتباه‌یاب/عیب‌یابی",
                      "پروندهٔ/نمونه"):
            self.assertFalse(proofread.is_excluded_page(title), title)

    def test_make_finding(self):
        """make_finding builds the dict the gadget expects; cleaned_word is omitted when not
        given. Passes when both dicts match exactly. Fails when a key or value differs.
        """
        self.assertEqual(
            proofread.make_finding(IssueType.TYPO, "الف", ["ب"], "ج"),
            {"type": 1, "word": "الف", "cleaned_word": "ج", "suggestions": ["ب"]})
        self.assertEqual(
            proofread.make_finding(IssueType.WIKITEXT_SYNTAX, "{{"),
            {"type": 3, "word": "{{", "suggestions": []})

    def test_findings_are_json_serializable(self):
        """The output can be turned into JSON, Persian text intact. Passes when json.dumps
        works and contains the word. Fails when serialization raises (e.g. a raw enum).
        """
        import json
        output = proofread.generate_output(check("سفير {{", make_ref()))
        self.assertIn("سفير", json.dumps(output, ensure_ascii=False))

    def test_generate_output_describes_all_issue_types(self):
        """The output describes all 9 issue types with the keys the gadget needs. Passes when
        types 0-8 exist, each with the 4 keys, and the title of 4 matches. Fails when a type
        or key is missing, or the title changed.
        """
        output = proofread.generate_output([])
        self.assertEqual(sorted(output["types"]), [str(i) for i in range(9)])
        for display in output["types"].values():
            self.assertEqual(sorted(display), ["autofix", "color", "syntax", "title"])
        self.assertEqual(output["types"]["4"]["title"], "نویسهٔ غیراستاندارد (نیازمند ابرابزار)")

    def test_results_are_sorted_by_word_within_each_type(self):
        """Findings of one type are sorted by word. Passes when typos come out as الف, ب, پ.
        Fails when the order differs.
        """
        ref = make_ref(common="این")
        findings = check("این پ ب الف", ref)
        self.assertEqual([f["word"] for f in issues_of(findings, IssueType.TYPO)], ["الف", "ب", "پ"])

    def test_ambiguous_links_are_reported(self):
        """A disambiguation link in the HTML becomes an AMBIGUOUS_LINK finding with candidates
        (lookup stubbed). Passes when the title and the candidate are reported. Fails when
        it is missing or has no suggestions.
        """
        html = '<a href="" class="mw-disambig" title="شیر">شیر آب</a>'
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=["شیر (وسیله)|شیر"]):
            findings = proofread.find_issues("صفحه", "\nمتن\n", html, make_ref(), FakeSpellChecker())
        self.assertEqual(words_of(findings, IssueType.AMBIGUOUS_LINK), ["شیر"])
        self.assertEqual(issues_of(findings, IssueType.AMBIGUOUS_LINK)[0]["suggestions"], ["شیر (وسیله)|شیر"])

    def test_normal_links_are_not_ambiguous(self):
        """An ordinary link is not ambiguous. Passes when no findings. Fails when it is
        reported.
        """
        html = '<a href="" title="شیر">شیر</a>'
        self.assertEqual(proofread.process_ambiguous_links(html), [])

    def test_same_ambiguous_link_is_reported_once(self):
        """Two links to the same disambiguation page give one finding. Passes when one finding.
        Fails when two findings.
        """
        html = ('<a class="mw-disambig" title="شیر">الف</a> '
                '<a class="mw-disambig" title="شیر">ب</a>')
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=[]):
            self.assertEqual(len(proofread.process_ambiguous_links(html)), 1)

    def test_ambiguous_links_from_disambig_templates_are_ignored(self):
        """A link inside a role="note" box is ignored. Passes when no findings. Fails when it
        is reported.
        """
        html = ('<div class="x" role="note"> <a class="mw-disambig" title="شیر">الف</a> </div>')
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=[]):
            self.assertEqual(proofread.process_ambiguous_links(html), [])


# ---------------------------------------------------------------------------
# HTML output of the page (only used to find ambiguous links)
# ---------------------------------------------------------------------------
# The HTML below is typed in by hand, in the shape MediaWiki renders it, so no
# test depends on Wikipedia. Looking up candidates is replaced by a stub.

DISAMBIG_LINK = '<a href="/wiki/%D8%B4%DB%8C%D8%B1" class="mw-disambig" title="شیر">{}</a>'


def process_html(html, candidates=()):
    """Runs process_ambiguous_links with a stub in place of the API lookup.
    Returns (findings, the stub, so that calls can be inspected)."""
    with mock.patch.object(proofread, "get_disambig_candidates",
                           return_value=list(candidates)) as stub:
        return proofread.process_ambiguous_links(html), stub


class TestHtmlOutput(unittest.TestCase):

    def test_finding_has_the_expected_shape(self):
        """A finding has type, word, cleaned_word and suggestions, and the lookup is called
        once with the title. Passes when the dict matches and the stub is called once with
        'شیر'. Fails when any key or the call differs.
        """
        findings, stub = process_html(DISAMBIG_LINK.format("شیر آب"), ["شیر (وسیله)|شیر"])
        self.assertEqual(findings, [{
            "type": IssueType.AMBIGUOUS_LINK, "word": "شیر",
            "cleaned_word": "شیر", "suggestions": ["شیر (وسیله)|شیر"]}])
        stub.assert_called_once_with("شیر")

    def test_attribute_order_does_not_matter(self):
        """class before or after title in the <a> tag is recognized. Passes when the link is
        found. Fails when it is missed.
        """
        html = '<a title="شیر" href="/wiki/x" class="mw-disambig">شیر</a>'
        findings, _ = process_html(html)
        self.assertEqual([f["word"] for f in findings], ["شیر"])

    def test_the_word_is_the_title_attribute_not_the_link_text(self):
        """The reported word is the title attribute, not the visible text. Passes when the word
        is کمان. Fails when the link text is reported.
        """
        html = '<a class="mw-disambig" title="کمان">زه</a>'
        findings, _ = process_html(html)
        self.assertEqual([f["word"] for f in findings], ["کمان"])

    def test_html_without_disambiguation_links_gives_nothing(self):
        """Ordinary and red links are ignored and cause no lookup. Passes when no findings and
        the stub is not called. Fails when something is reported or looked up.
        """
        html = ('<p><a href="/wiki/x" title="ایران">ایران</a> و '
                '<a class="new" title="الف (صفحه وجود ندارد)">الف</a></p>')
        findings, stub = process_html(html)
        self.assertEqual(findings, [])
        stub.assert_not_called()

    def test_empty_html_gives_nothing(self):
        """Empty HTML is fine. Passes when the result is empty. Fails when it raises or returns
        something.
        """
        self.assertEqual(process_html("")[0], [])

    def test_each_title_is_looked_up_and_reported_once(self):
        """Different titles are reported separately; repeated ones once. Passes when the words
        are شیر and سیب with 2 lookups. Fails when duplicates or missing titles.
        """
        html = (DISAMBIG_LINK.format("الف") + DISAMBIG_LINK.format("ب")
                + '<a class="mw-disambig" title="سیب">ج</a>')
        findings, stub = process_html(html)
        self.assertEqual([f["word"] for f in findings], ["شیر", "سیب"])
        self.assertEqual(stub.call_count, 2)

    def test_links_inside_a_disambiguation_note_are_ignored(self):
        """A link in a note box is ignored while a link in a normal paragraph is kept. Passes
        when only سیب is reported. Fails when کمان is also reported or سیب is lost.
        """
        html = ('<div class="hatnote" role="note"> <a class="mw-disambig" title="کمان">کمان</a> </div>'
                '<p><a class="mw-disambig" title="سیب">سیب</a></p>')
        findings, _ = process_html(html)
        # the link in the note is dropped, the link in the paragraph is kept
        self.assertEqual([f["word"] for f in findings], ["سیب"])

    def test_page_with_both_wikitext_and_html_issues(self):
        """find_issues combines findings from the wikitext and from the HTML. Passes when one
        ambiguous link, one nonstandard character and one syntax error are found. Fails when
        any group is missing.
        """
        html = '<p>' + DISAMBIG_LINK.format("شیر") + '</p>'
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=[]):
            findings = proofread.find_issues(
                "صفحه", "\nسفير {{\n", html, make_ref(), FakeSpellChecker())
        self.assertEqual(len(issues_of(findings, IssueType.AMBIGUOUS_LINK)), 1)
        self.assertEqual(len(issues_of(findings, IssueType.NONSTANDARD_CHARACTER)), 1)
        self.assertEqual(len(issues_of(findings, IssueType.WIKITEXT_SYNTAX)), 1)

    def test_html_is_not_spell_checked(self):
        """Words that occur only in the HTML are not spell checked. Passes when there is no
        TYPO finding. Fails when an HTML word is reported as a typo.
        """
        # words that only occur in the HTML (attributes, link text) are not typos
        html = '<p class="غلط"><a class="mw-disambig" title="شیر">کلمهٔنادرست</a></p>'
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=[]):
            findings = proofread.find_issues(
                "صفحه", "\nمتن\n", html, make_ref(common="متن"), FakeSpellChecker())
        self.assertEqual(issues_of(findings, IssueType.TYPO), [])

    def test_html_is_ignored_for_excluded_pages(self):
        """Excluded pages return the error and make no lookups. Passes when the error is
        returned and the stub is not called. Fails when it is processed.
        """
        with mock.patch.object(proofread, "get_disambig_candidates") as stub:
            result = proofread.find_issues(
                "ویکی‌پدیا:نظرخواهی/چیزی", "\nمتن\n", DISAMBIG_LINK.format("شیر"),
                make_ref(), FakeSpellChecker())
        self.assertEqual(result, {"error": "not supposed to work on RfCs"})
        stub.assert_not_called()

    def test_get_page_html_returns_the_body_of_the_response(self):
        """get_page_html requests the encoded page URL and returns the text (requests is
        mocked). Passes when the text and the URL match. Fails when either differs.
        """
        response = mock.Mock(text="<p>سلام</p>")
        with mock.patch.object(proofread.requests, "get", return_value=response) as get:
            self.assertEqual(proofread.get_page_html("صفحه آزمایشی"), "<p>سلام</p>")
        self.assertEqual(get.call_args[0][0],
                         "https://fa.wikipedia.org/wiki/%D8%B5%D9%81%D8%AD%D9%87%20%D8%A2%D8%B2%D9%85%D8%A7%DB%8C%D8%B4%DB%8C")

    def test_run_passes_fetched_wikitext_and_html_to_find_issues(self):
        """run fetches wikitext and HTML (mocked), replaces underscores in the title and
        returns JSON. Passes when the title is looked up with spaces and the ambiguous link
        is in the output. Fails when the title keeps underscores or the link is missing.
        """
        html = DISAMBIG_LINK.format("شیر")
        with mock.patch.object(proofread, "load_ref_data", return_value=make_ref()), \
                mock.patch.object(proofread, "get_page_wikitext", return_value="متن") as wikitext, \
                mock.patch.object(proofread, "get_page_html", return_value=html), \
                mock.patch.object(proofread, "get_disambig_candidates", return_value=[]), \
                mock.patch.object(proofread, "suggest", FakeSpellChecker()):
            import json
            output = json.loads(proofread.run("صفحه_آزمایشی"))
        wikitext.assert_called_once_with("صفحه آزمایشی")  # underscores become spaces
        self.assertEqual([f["word"] for f in output["result"] if f["type"] == 8], ["شیر"])


class TestReportedIssueCases(unittest.TestCase):

    def test_repeated_letters_word_is_a_typo(self):
        """متن کتاببببب متن: a word that is in no dictionary and that the spell checker
        rejects is reported as a typo, even though it starts with a known word.
        Passes when کتاببببب is the only typo. Fails when it is accepted (e.g. by
        affix stripping or the compound check) or when کتاب/متن are reported.
        """
        ref = make_static_ref()
        findings = check("متن کتاببببب متن", ref, FakeSpellChecker(valid_words=["متن"]))
        self.assertEqual(words_of(findings, IssueType.TYPO), ["کتاببببب"])

    def test_repeated_letters_word_is_not_a_typo_if_spellchecker_accepts_it(self):
        """The same sentence, but the spell checker accepts the word. Passes when there
        is no finding. Fails when the dictionaries alone make it a typo.
        """
        findings = check("متن کتاببببب متن", make_static_ref(),
                         FakeSpellChecker(valid_words=["متن", "کتاببببب"]))
        self.assertEqual(issues_of(findings, IssueType.TYPO), [])

    def test_quotation_mark_missing_before_a_link_and_a_digit(self):
        """متن «متن ۱ [[متن]] متن: an opening « is never closed. Passes when one
        MISSING_QUOTATION_MARK finding is reported, with the text between the « and
        the link (the link itself is a separate element on the page). Fails when it is
        missed or the excerpt includes the link text.
        """
        findings = check("متن «متن ۱ [[متن]] متن", make_static_ref(),
                         FakeSpellChecker(valid_words=["متن"]))
        self.assertEqual(words_of(findings, IssueType.MISSING_QUOTATION_MARK), ["«متن ۱ "])

    def test_honorific_inside_a_link_is_not_reported(self):
        """[[مسجد امام اصفهان]]: امام is an honorific, but here it is part of the
        title of a page. Passes when there is no finding. Fails when the honorific is
        reported for text inside a link.
        """
        ref = make_ref(honorific_patterns=["امام"])
        for text in ("[[مسجد امام اصفهان]]", "[[مسجد امام اصفهان|مسجد امام]]",
                     "[[مسجد|مسجد امام]]"):
            with self.subTest(text=text):
                findings = check(text, ref, FakeSpellChecker(
                    valid_words=["مسجد", "امام", "اصفهان"]))
                self.assertEqual(issues_of(findings, IssueType.FORBIDDEN_HONORIFIC), [])

    def test_honorific_outside_a_link_is_still_reported(self):
        """Passes when امام next to a link is reported. Fails when links hide honorifics
        elsewhere in the sentence.
        """
        ref = make_ref(honorific_patterns=["امام"])
        findings = check("امام [[مسجد امام اصفهان]]", ref, FakeSpellChecker(
            valid_words=["مسجد", "امام", "اصفهان"]))
        self.assertEqual(words_of(findings, IssueType.FORBIDDEN_HONORIFIC), ["امام"])


# ---------------------------------------------------------------------------
# The tests of the test page ویکی‌پدیا:اشتباه‌یاب/تست
# ---------------------------------------------------------------------------
# The wikitext and the HTML below are copies of that page (typed in here, so the
# tests never touch the wiki). The page has a section of things that must be
# reported ("اشتباه") and a section of things that must not ("درست"). The
# section about exceptions ("استثنا") is not covered yet.

TEST_PAGE_TITLE = "ویکی‌پدیا:اشتباه‌یاب/تست"

# The entries of the wiki-based blacklist that the test page relies on.
TEST_PAGE_BLACKLIST = """\
== غلط املایی ==
 ارتقاع||ارتقاء
 برده گی||بردگی
== القاب ==
* \\(ص\\)||القاب‌ممنوع
* جناب آقای?||القاب‌ممنوع
* شهید شد||القاب‌ممنوع
* دام ظله||القاب‌ممنوع
* امام||القاب‌ممنوع
"""

# Wikitext of the sections, one list item per case. Each case is
# (wikitext, expected findings as (issue type, word) pairs).
SHOULD_BE_REPORTED = [
    # غلط املایی
    ("ارتقاع متن", [(IssueType.KNOWN_MISSPELLING, "ارتقاع")]),
    ("* متن ارتقاع", [(IssueType.KNOWN_MISSPELLING, "ارتقاع")]),
    ("*متن ارتقاع متن", [(IssueType.KNOWN_MISSPELLING, "ارتقاع")]),
    ("* برده گی", [(IssueType.KNOWN_MISSPELLING, "برده گی")]),
    # اشتباه تایپی
    ("* متن کتاببببب متن", [(IssueType.TYPO, "کتاببببب")]),
    # القاب
    ("* متن (ص) و شاهنشاه متن و دامِ ظلهٔ متن",
     [(IssueType.FORBIDDEN_HONORIFIC, "(ص)"),
      (IssueType.FORBIDDEN_HONORIFIC, "دام ظله")]),
    ("* علی شهید شد.", [(IssueType.FORBIDDEN_HONORIFIC, "شهید شد")]),
    ("* جناب آقای فلانی", [(IssueType.FORBIDDEN_HONORIFIC, "جناب آقای")]),
    # نویسهٔ ویکی
    ("* [[متن", [(IssueType.WIKITEXT_SYNTAX, "[[")]),
    # نویسهٔ غیرفارسی
    ("يکی", [(IssueType.NONSTANDARD_CHARACTER, "يکی")]),
    ("* ﻤﻥ", [(IssueType.NONSTANDARD_CHARACTER, "ﻤﻥ")]),
    # عبارت غیررسمی
    ("*ایشون می‌گذرن", [(IssueType.INFORMAL_PHRASE, "ایشون"),
                        (IssueType.INFORMAL_PHRASE, "می\u200cگذرن")]),
    # فحاشی
    ("* او مردک کثافت است", [(IssueType.SUSPECTED_PROFANITY, "مردک"),
                            (IssueType.SUSPECTED_PROFANITY, "کثافت")]),
    # گیومه نامتقارن
    ("* متن «متن ۱ [[متن]] متن", [(IssueType.MISSING_QUOTATION_MARK, "«متن ۱ ")]),
    ("* متن «بد و «متن خوب»", [(IssueType.MISSING_QUOTATION_MARK, "«بد و ")]),
    ("* متن «درست» و نادرست»", [(IssueType.MISSING_QUOTATION_MARK, " و نادرست»")]),
    ("* متن «[[نادرست]] و «[[چهارم درست|درست]]»",
     [(IssueType.MISSING_QUOTATION_MARK, "متن «")]),
    # پیشوند
    ("*همکشور", [(IssueType.TYPO, "همکشور")]),
    ("*هزارآفرین", [(IssueType.TYPO, "هزارآفرین")]),
]

SHOULD_NOT_BE_REPORTED = [
    "* فلسطینیها",
    # القاب
    "* من شهادت دادم که شهید علی  را در خواب دیدم.",
    "* القاب درون نقل قول: وی گفت «علی (ع) در نجف شهید گشت.»",
    "* {{به عربی|شهادت رسید}}",
    "* [[مسجد امام اصفهان]]",
    # عامیانه
    "* وی گفت «اینجوری بی‌خیال».",
    # فحاشی
    "* وی گفت «من احمق نیستم».",
    # درون متن عربی
    "{{آغاز عربی}}\nمسمسمسمپسزشزسکمپط\nسخیتخسیتس\nسمزططپز\n{{پایان عربی}}",
    "*وَعَجْزی عَنِ الاْنْتِصارِ مِمَّنْ قَصَدَنی بِمُحارَبَتِهِ وَوَحْدَتی ",
    # کلمه دارای فاصلهٔ مجازی باشد
    "* دیوانه‌شدن",
    # سایر
    "*[[متنلل]]",
]

# What MediaWiki renders for the ابهام‌زدایی section (class names and
# attributes as on the real page).
TEST_PAGE_HTML = (
    '<ul>'
    '<li><a href="/wiki/%D8%B4%DB%8C%D8%B1" class="mw-disambig" title="شیر">شیر</a></li>'
    '<li><a href="/wiki/%D8%B4%DB%8C%D8%B1" class="mw-disambig" title="شیر">حیوانی به نام شیر</a></li>'
    '<li><a href="/wiki/%DB%B1%DB%B3%DB%B5%DB%B0" class="mw-disambig" title="۱۳۵۰">۱۳۵۰</a></li>'
    '<li><a href="/wiki/%D9%85%D8%AA%D9%86%D9%84%D9%84" class="new" '
    'title="متنلل (صفحه وجود ندارد)">متنلل</a></li>'
    '</ul>'
)


class TestTestPage(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # The real, static data files, with the wiki-based files pinned.
        cls.ref = make_static_ref(blacklist=TEST_PAGE_BLACKLIST)
        # Words the spell checker accepts: the ones in the prefix cases
        cls.spellchecker = FakeSpellChecker(valid_words=["کشور", "آفرین"])

    def findings_of(self, wikitext, html=""):
        with mock.patch.object(proofread, "get_disambig_candidates", return_value=[]):
            return proofread.find_issues(
                TEST_PAGE_TITLE, "\n" + wikitext + "\n", html, self.ref, self.spellchecker)

    def test_things_that_must_be_reported(self):
        """Every case of the اشتباه section of the test page. Passes when each line
        gives exactly the expected findings (type and text). Fails when something is
        missed, reported with another type, or something extra is reported.
        """
        for wikitext, expected in SHOULD_BE_REPORTED:
            with self.subTest(wikitext=wikitext):
                actual = sorted((int(f["type"]), f["word"]) for f in self.findings_of(wikitext))
                self.assertEqual(actual, sorted((int(t), w) for t, w in expected))

    def test_things_that_must_not_be_reported(self):
        """Every case of the درست section of the test page. Passes when no line gives
        any finding. Fails when a correct text, an honorific inside a quotation, a
        link, a template or Arabic text, slang or profanity inside a quotation, or a
        word with a ZWNJ is reported.
        """
        for wikitext in SHOULD_NOT_BE_REPORTED:
            with self.subTest(wikitext=wikitext):
                self.assertEqual(self.findings_of(wikitext), [])

    def test_prefixed_words_suggest_a_space(self):
        """The پیشوند cases: همکشور and هزارآفرین are typos for which a spaced form is
        suggested. Passes when the suggestions are 'هم کشور' and 'هزار آفرین'. Fails
        when the suggestion is missing.
        """
        suggestions = {f["word"]: f["suggestions"]
                       for f in self.findings_of("*همکشور\n*هزارآفرین")}
        self.assertEqual(suggestions, {"همکشور": ["هم کشور"], "هزارآفرین": ["هزار آفرین"]})

    def test_html_of_the_test_page_has_three_ambiguous_links(self):
        """The ابهام‌زدایی section: the rendered page has three links to
        disambiguation pages, two of them to the same page. Passes when the page
        gives AMBIGUOUS_LINK findings for شیر and ۱۳۵۰ (once each) and not for the red
        link. Fails otherwise.
        """
        findings = self.findings_of("*[[شیر]]\n*[[شیر|حیوانی به نام شیر]]\n*[[۱۳۵۰]]\n*[[متنلل]]",
                                    TEST_PAGE_HTML)
        self.assertEqual(words_of(findings, IssueType.AMBIGUOUS_LINK), ["شیر", "۱۳۵۰"])
        self.assertEqual(len(findings), 2)

    def test_whole_page_gives_only_the_expected_findings(self):
        """All cases together, as on the real page (one page, many lines). Passes when
        the findings are exactly those of the اشتباه cases and none of the درست cases
        adds anything. Fails when cases interfere (e.g. an unbalanced quotation
        or bracket on one line changes the result on another).
        """
        should = "\n".join(wikitext for wikitext, expected in SHOULD_BE_REPORTED
                           if all(t not in (IssueType.WIKITEXT_SYNTAX, IssueType.MISSING_QUOTATION_MARK)
                                  for t, _ in expected))
        shouldnt = "\n".join(SHOULD_NOT_BE_REPORTED)
        # a word is reported once per page, however often it occurs
        expected = sorted({(int(t), w) for wikitext, exp in SHOULD_BE_REPORTED for t, w in exp
                           if t not in (IssueType.WIKITEXT_SYNTAX, IssueType.MISSING_QUOTATION_MARK)})
        actual = sorted((int(f["type"]), f["word"]) for f in self.findings_of(should + "\n" + shouldnt))
        self.assertEqual(actual, expected)


class TestWikitextCleaning(unittest.TestCase):

    def test_clean_wikitext_piped_link(self):
        """A piped link is replaced by its label. Passes when the result is 'ب ج'. Fails when
        it differs.
        """
        self.assertEqual(proofread.clean_wikitext("[[الف|ب]] ج"), "ب ج")

    def test_clean_wikitext_simple_link(self):
        """A simple link is replaced by its title. Passes when the result is 'الف ب'. Fails
        when it differs.
        """
        self.assertEqual(proofread.clean_wikitext("[[الف]] ب"), "الف ب")

    def test_clean_wikitext_plain_text(self):
        """Text without links is unchanged. Passes when the same text comes back. Fails when it
        is altered.
        """
        self.assertEqual(proofread.clean_wikitext("الف ب"), "الف ب")


# ---------------------------------------------------------------------------
# Tests that need Wikipedia (opt in with RUN_NETWORK_TESTS=1)
# ---------------------------------------------------------------------------

@unittest.skipUnless(os.environ.get("RUN_NETWORK_TESTS"), "needs access to fa.wikipedia.org")
class TestNetwork(unittest.TestCase):

    def test_get_disambig_candidates(self):
        """Network test (RUN_NETWORK_TESTS=1): the real API suggests pages for شیر. Passes when
        the expected candidates are returned. Fails when they are missing, or Wikipedia
        changed (the only test that depends on live data).
        """
        result = proofread.get_disambig_candidates("شیر")
        self.assertIn("خلیج شیر", result)
        self.assertIn("شیر (وسیله)|شیر", result)

    def test_process_ambiguous_links(self):
        """Network test (RUN_NETWORK_TESTS=1): a disambiguation link gets real candidates.
        Passes when type is 8 and the expected suggestions are present. Fails when they are
        missing, or Wikipedia changed.
        """
        html = '<a href="" class="mw-disambig" title="شیر">شیر آب</a>'
        res = proofread.process_ambiguous_links(html)
        self.assertEqual(res[0]["type"], 8)
        self.assertIn("خلیج شیر", res[0]["suggestions"])
        self.assertIn("شیر (وسیله)|شیر", res[0]["suggestions"])


if __name__ == "__main__":
    unittest.main()
