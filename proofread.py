#!/usr/bin/env python3
# -*- coding: utf-8  -*-
#
# Reza (User:reza1615), 2011
# Huji (User:Huji), 2025
#
# Distributed under the terms of the MIT license.
#
"""Finds typos and other writing problems in the wikitext of a page on Persian
Wikipedia. The output is consumed by the "proofreader" (اشتباه‌یاب) gadget.

How it works
============
`run()` fetches a page and calls `find_issues()`, which works in four stages:

1. Structural checks on the raw wikitext (`find_wikitext_syntax_errors`):
   unbalanced `{{ }}`, `[[ ]]`, `<!-- -->` and `« »`.

2. Text extraction (`prepare_text`): everything that is not ordinary Persian
   prose (templates, links, URLs, tags, Latin text, digits, punctuation, ...)
   is stripped away, and the remaining prose is split into words.

3. Pattern checks on the prose (reference data lists, see `ReferenceData`):
   forbidden honorifics, known misspellings, slang and profanity.

4. Word checks. Every distinct word of the prose goes through, in order:
   a. nonstandard characters (Arabic ي/ك, presentation forms, ...). These are
      always wrong on fa.wikipedia, so this check is a plain character test
      and does not depend on any dictionary.
   b. dictionaries (`find_unknown_words`): a word is accepted if it, or its
      stem after removing affixes, is a known word or a conjugated verb.
   c. compound words joined by a ZWNJ are accepted if all their parts are known.
   d. the Hunspell spell checker is the final judge for what is left; words it
      rejects are reported as typos together with its suggestions.

Each problem is reported as a "finding": a JSON-serializable dict with at
least the keys `type` (an `IssueType`), `word` and `suggestions`.
"""
import json
import logging
import os
import re
import sys
import time
import unicodedata
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Callable, Iterable, Optional

import requests

import suggest


log = logging.getLogger('logger')

DATA_DIR = Path(__file__).resolve().parent / "data"

ZWNJ = "\u200c"  # zero-width non-joiner, the "half space" of Persian typing


class IssueType(IntEnum):
    """Kinds of findings. The numeric values are part of the API contract with
    the JavaScript gadget (see `ISSUE_TYPE_DISPLAY`), so don't renumber them.
    """
    FORBIDDEN_HONORIFIC = 0    # e.g. a title of respect that Wikipedia avoids
    TYPO = 1                   # word unknown to the dictionaries and Hunspell
    KNOWN_MISSPELLING = 2      # listed with its correction in the user blacklist
    WIKITEXT_SYNTAX = 3        # unbalanced {{ }}, [[ ]], <!-- -->, ...
    NONSTANDARD_CHARACTER = 4  # Arabic ي/ك, presentation forms, ...
    INFORMAL_PHRASE = 5        # colloquial wording
    SUSPECTED_PROFANITY = 6
    MISSING_QUOTATION_MARK = 7  # « without » or » without «
    AMBIGUOUS_LINK = 8         # link to a disambiguation page


# Presentation (isolated/initial/medial/final) forms of Arabic-script letters.
# They look like normal letters but are different code points.
PRESENTATION_FORMS = "ﭖﭗﭘﭙﭺﭻﭼﭽﮊﮋﮎﮏﮐﮑﻙﻚﻛﻜﮒﮓﮔﮕﮤﮥﯼﯽﯾﯿﻯﻰﻱﻲﻳﻴﺁﺁﺂﺄﺃﺃﺅﺅﺆﺇﺈﺇﺉﺊﺋﺌﺍﺎﺏﺐﺑﺒﺕﺖﺗﺘﺙﺚﺛﺜﺝﺞﺟﺠﺡﺢﺣﺤﺥﺦﺧﺨﺩﺪﺫﺬﺭﺮﺯﺰﺱﺲﺳﺴﺵﺶﺷﺸﺹﺺﺻﺼﺽﺾﺿﻀﻁﻂﻃﻄﻅﻆﻇﻈﻉﻊﻋﻌﻍﻎﻏﻐﻑﻒﻓﻔﻕﻖﻗﻘﻝﻞﻟﻠﻡﻢﻣﻤﻥﻦﻧﻨﻩﻪﻫﻬﻫﻭﻮﻰﻲﻵﻶﻸﻷﻹﻺﻻﻼ"

# Arabic/Urdu/Kurdish letters that look like a Persian letter but are not
# (ك for ک, ي and ى for ی, ہ ە ھ for ه, plus a few presentation forms).
LOOKALIKE_LETTERS = "كﮑﮐﮏﮎﻜﻛﻚﻙىﻯيہەھﻰ"

LEFT_TO_RIGHT_MARK = "‎"
RIGHT_TO_LEFT_MARK = "‏"

# A word containing any of these characters is a "nonstandard character" issue.
NONSTANDARD_CHARACTER_REGEX = re.compile(
    "[" + re.escape(PRESENTATION_FORMS + LOOKALIKE_LETTERS
                    + LEFT_TO_RIGHT_MARK + RIGHT_TO_LEFT_MARK) + "]"
)

# Characters that NFKC normalization doesn't turn into the Persian letter.
_LOOKALIKE_TO_PERSIAN = str.maketrans({
    "ي": "ی",  # ي (Arabic yeh)         -> ی
    "ى": "ی",  # ى (alef maksura)       -> ی
    "ك": "ک",  # ك (Arabic kaf)         -> ک
    "ہ": "ه",  # ہ (heh goal)           -> ه
    "ە": "ه",  # ە (ae)                 -> ه
    "ھ": "ه",  # ھ (do-chashmee heh)    -> ه
    LEFT_TO_RIGHT_MARK: None,
    RIGHT_TO_LEFT_MARK: None,
})


def normalize_persian_characters(word: str) -> str:
    """Replaces nonstandard characters in a word with the standard Persian
    ones, e.g. سفير -> سفیر. Presentation forms are first decomposed to their
    base letters (NFKC), then lookalike letters are mapped to Persian letters.

    Args:
        word (str): A word, possibly containing nonstandard characters

    Returns:
        str: The word with standard Persian characters only
    """
    return unicodedata.normalize("NFKC", word).translate(_LOOKALIKE_TO_PERSIAN)


# Characters that are kept when extracting the Persian prose from wikitext:
# space, ZWNJ, Arabic-script letters (incl. Persian-specific ones and the
# lookalikes above), presentation forms, parentheses, « », diacritics, hamza.
_PROSE_CHARACTERS = (
    r' \u200c\u0621-\u064a\u0653-\u0655\u067e\u0686\u0698\u06af\u06a9\u0643\u06aa\ufed9\ufeda\u06cc\ufef1\ufef2\u0643\ufb91\ufb90\ufb8f\ufb8e\ufedc\ufedb\ufeda\ufed9\u0649\ufeef\u064a\u06c1\u06d5\u06be\ufef0-\ufef4\(\)\u00ab\u00bb' + PRESENTATION_FORMS + r'\u064b-\u0654\u0654\u0650\u0652\u0670\u0623\u0625\u0624\u0626\u0621\u0629\u0653'
)
_NOT_PROSE_REGEX = re.compile(r'([^' + _PROSE_CHARACTERS + r'])+')

# Punctuation, digits, Latin letters and wikitext syntax characters.
_PUNCTUATION_REGEX = re.compile(r"""([\^\%\$\#\@\&\,\=\{\[\}\]\'\|\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9\u06f0\?\.\!\u061f\u060c\:\u061b\"\/\\\t\'\*\+\\u2013\-\n0-9\u066c\u066ba-zA-Z\_\\u0640])+""")

# Various exotic whitespace characters (and U+FFFD), all treated as a space.
_UNUSUAL_SPACES_REGEX = re.compile(r'[\ufffd\u00a0\u1680\u180e\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000]')

# Tags whose content is not prose and is ignored altogether.
_NON_PROSE_TAGS_REGEX = re.compile(
    r'<(nowiki|math|code|pre|source|syntaxhighlight|blockquote)'
    r'(?:[^<]|<(?!\/\1>))*?<\/\1>'
)
_HTML_COMMENT_REGEX = re.compile(r'\<\!\-\-(?:[^-]|-(?!->))*?\-\-\>')
_TEMPLATE_PARAMETER_REGEX = re.compile(r'\{\{\{[^\}\{]+\}\}\}')

# Arabic diacritics (harakat, shadda, sukun, dagger alif, ...).
_DIACRITICS = r'\u0651\u064e\u0650\u064f\u064b\u064d\u064c\u0652\u0670\u0653'
_ALL_MARKS_REGEX = re.compile(r'([\u064b-\u0654\u0654\u0650\u0652\u0670])+')
# Hamza and similar letters that are typical of Arabic (not Persian) words.
_HAMZA_LIKE = r'\u0623\u0625\u0624\u0626\u0621\u0629\u0653'
# A whitespace-delimited token that contains a diacritic or a hamza-like letter.
_VOCALIZED_TOKEN_REGEX = re.compile(r'(?=\S*[\u0623\u0625\u0624\u0626\u0621\u0629\u0653\u064e\u0650\u064f\u064b\u064d\u064c\u0652\u0670\u0653])\S+\s')

# Punctuation that is removed when building the variants of a page title.
_TITLE_PUNCTUATION_REGEX = re.compile(r"""([\(\)\^\%\$\#\@\&\,\=\{\[\}\]\'\|\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9\u06f0\?\.\!\u061f\u00bb\u00ab\u060c\:\u061b\"\/\\\t\'\*\+\\u2013\-\n0-9\u066c\u066ba-zA-Z\_\\u0640])+""")


# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------

@dataclass
class ReferenceData:
    """The word lists and patterns the checks are based on.

    Attributes:
        honorific_patterns: Forbidden honorifics (regex fragments), including
            the variants with Arabic ي/ك.
        known_misspellings: Maps a known misspelling to its correction,
            including the variants with Arabic ي/ك.
        common_words: The most common Persian words, plus the user whitelist.
        dictionary_words: A large dictionary of Persian words.
        wiki_titles: Words that are used in titles of Wikipedia pages.
        slang_patterns: Regexes that find colloquial wording.
        profanity_patterns: Regexes that find profanity.
        past_verbs_pattern: Regex alternation of Persian past verb stems.
        present_verbs_pattern: Regex alternation of Persian present verb stems.
    """
    honorific_patterns: list = field(default_factory=list)
    known_misspellings: dict = field(default_factory=dict)
    common_words: frozenset = frozenset()
    dictionary_words: frozenset = frozenset()
    wiki_titles: frozenset = frozenset()
    slang_patterns: list = field(default_factory=list)
    profanity_patterns: list = field(default_factory=list)
    past_verbs_pattern: str = "(?!)"      # matches nothing
    present_verbs_pattern: str = "(?!)"   # matches nothing


def get_page_wikitext(title: str) -> str:
    """Fetches the source wikitext of a page on Persian Wikipedia.

    Args:
        title (str): Title of the page.

    Returns:
        str: Sourece wikitext of the page.
    """
    wikitext = ""
    try:
        wikitext = list(
            requests.get(
                "https://fa.wikipedia.org/w/api.php",
                params={
                    "titles": title,
                    "action": "query",
                    "prop": "revisions",
                    "rvprop": "content",
                    "format": "json",
                    "rvslots": "main",
                },
            )
            .json()["query"]["pages"]
            .values()
        )[0]["revisions"][0]["slots"]["main"]["*"]
    except Exception:
        time.sleep(2)
        try:
            wikitext = list(
                requests.get(
                    "https://fa.wikipedia.org/w/api.php",
                    params={
                        "titles": title,
                        "action": "query",
                        "prop": "revisions",
                        "rvprop": "content",
                        "format": "json",
                        "rvslots": "main",
                    },
                )
                .json()["query"]["pages"]
                .values()
            )[0]["revisions"][0]["slots"]["main"]["*"]
        except Exception:
            # TODO: better error handling
            return None

    return wikitext


def get_page_html(title: str) -> str:
    """Fetches the HTML output of a page on Persian Wikipedia.

    Args:
        title (str):Title of the page

    Returns:
        str: HTML output of the page
    """
    url = "https://fa.wikipedia.org/wiki/" + urllib.parse.quote(title)
    req = requests.get(url)
    return req.text


def update_ref_data(restart_webservice=False) -> str:
    """Updates specific reference data files based on the content of
    corresponding pages on Wikipedia.

    Args:
        restart_webservice (bool, optional): Whether to restart the webserver.
        Defaults to False.

    Returns:
        str: Final status of the update process, in JSON format.
    """
    file_to_page = {
        "user_provided_blacklist.txt": "ویکی\u200cپدیا:اشتباه\u200cیاب/فهرست",
        "user_provided_whitelist.txt": "ویکی\u200cپدیا:اشتباه\u200cیاب/فهرست موارد درست",
    }

    try:
        for file_name, page in file_to_page.items():
            path = DATA_DIR / file_name
            current = path.read_text(encoding="utf-8")
            updated = get_page_wikitext(page).replace("{{/بالا}}", "") \
                .lstrip("\n")

            if current != updated:
                path.write_text(updated, encoding="utf-8")

        output = "{\"response\": \"Update successful\"}"
    except Exception:
        output = "{\"response\": \"Update failed\"}"

    if restart_webservice:
        os.system('toolforge webservice restart')

    return output


def process_ambiguous_links(html: str) -> list[dict]:
    """Find ambibuous ambiguous_links in the provided HTML. This function ignores
    ambiguous ambiguous_links that are created by disambig templates. For each
    ambiguous link_html it finds, it attemps to suggest alternative ambiguous_links by
    retrieving the titles of pages that were linked from the ambiguous
    link_html target.

    Args:
        html (str): HTML output of a Wikipedia page

    Returns:
        list[dict]: A list of dictionaries, with each item representing a
                    proofread output item.
    """
    seen_titles = []
    output = []

    # ignore ambiguous ambiguous_links that are generated by disambig templates
    html = re.sub(
        r'<div [^>]*?role="note"[^>]*?>[^<]*<a[^>]*?class="mw-disambig"[^>]*?>[^>]*?<\/a>[^>]*?<\/div>', "", html
    )

    ambiguous_link_regex = re.compile(r"<a [^>]*?(class=\"mw-disambig\" [^>]*?title=\"[^\"]+?\"|" +  # noqa:W504
                     r"title=\"[^\"]+?\" [^>]*?class=\"mw-disambig\")" +  # noqa:W504
                     r"[^>]*?>.*?<\/a>")

    ambiguous_links = ambiguous_link_regex.findall(html)

    for link_html in ambiguous_links:
        title = re.findall(r"title=\"(.+?)\"", link_html)[0]

        if title not in seen_titles:
            suggestions = get_disambig_candidates(title)
            seen_titles.append(title)
            output.append({
                "type": IssueType.AMBIGUOUS_LINK,
                "word": title,
                "cleaned_word": title,
                "suggestions": suggestions,
            })

    return output


def get_disambig_candidates(title: str) -> list[str]:
    """Given the title of a dismabiguation page, suggests candidate pages that
    can be used instead of it to resolve an ambiguous page_link. This function only
    returns those pages linked from the diasmbiguation page whose title
    contains the title of the disambiguation page.

    Args:
        title (str): Title of the dismabiguation page

    Returns:
        list[str]: A list of candidate page titles
    """
    output = []
    title = title.replace("_", " ")

    params = {
        "action": "query",
        "prop": "page_links",
        "titles": title,
        "pllimit": 500,
        "plnamespace": 0,
        "format": "json",
    }

    try:
        page_links = list(
            requests.post("https://fa.wikipedia.org/w/api.php", params)
            .json()["query"]["pages"]
            .values()
        )[0]["page_links"]
    except Exception:
        time.sleep(2)
        try:
            page_links = list(
                requests.post("https://fa.wikipedia.org/w/api.php", params)
                .json()["query"]["pages"]
                .values()
            )[0]["page_links"]
        except Exception:
            # TODO: better error handling
            page_links = []

    for page_link in page_links:
        # if the original page_link title doesn't appear in the candidate, ignore it
        if title not in page_link["title"]:
            continue

        candidate = page_link["title"]

        parenthetical_match = re.match(r"^([^()]+) \(.+\)$", candidate)

        # if the candidate's title ends with a parenthetical, wikify it
        if parenthetical_match is not None:
            candidate = candidate + "|" + parenthetical_match[1]

        output.append(candidate)

    return output


def suggest_spaced_conjunction(word: str, spellchecker=suggest) -> Optional[str]:
    """For words that appear to start with a prefix (like "و" or "در"),
    suggests an alternative spelling in which the prefix is separated by a
    space from the rest of the word. Only suggested if the word itself is
    invalid and the rest of the word is valid.

    Args:
        word (str): The original word
        spellchecker: Object with a `valid(word)` function (default: Hunspell)

    Returns:
        str: The prefix, a space, and the rest of the original word; or None
        if the word is valid or no such split makes it valid.
    """
    prefix_regex = re.compile(r'^(و|در|با|هم|از|که|هزار)(\S.*)$')
    if spellchecker.valid(word):
        return None
    match = prefix_regex.match(word)
    if match and spellchecker.valid(match[2]):
        return match[1] + " " + match[2]
    return None


def clean_wikitext(wikitext: str) -> str:
    """Remove some wiki syntax from wikitext. This helps with finding the corresponding
    piece of text on the screen by the JS code.

    Args:
        wikitext (str): Some wikitext

    Returns:
        str: The output string
    """
    # [[target|label]] -> label
    wikitext = re.sub(r"\[\[([^|]+)\|([^\]]+)\]\]", r"\2", wikitext)

    # [[target]] -> target
    wikitext = re.sub(r"\[\[([^\]]+)\]\]", r"\1", wikitext)

    return wikitext


def find_asymmetrical_quotation_marks(wikitext: str) -> list[str]:
    """Find cases of asymmetrical Persian quotation marks. For each case,
    the function generates a brief output consisting only of as little text as
    necessary for the user to identify those segments in the text of the page.

    Args:
        wikitext (str): Some wikitext

    Returns:
        list[str]: A list of strings representing each case of asymmeterical
        quotation marks.

    """
    output = []

    # The gadget finds an excerpt by searching the text of the rendered page,
    # where a link is a separate element. So an excerpt must not contain a
    # link: it is cut where the first link begins (or the last one ends).
    # If nothing but the quotation mark is left, a few words of the plain
    # text next to it are added, so that the excerpt can be told apart.
    def context_words(text: str, before: bool) -> str:
        """Up to two words of plain text next to the mark."""
        if before:
            # the list marker of a line is not part of the text on the page
            text = re.sub(r"^\s*[*#:;]+\s*", "", text)
            text = re.split(r"\]\]|\}\}", text)[-1]
        else:
            text = re.split(r"\[\[|\{\{", text)[0]
        words = re.findall(r"\S+\s*" if before else r"\s*\S+", text)
        return "".join(words[-2:] if before else words[:2])

    # find all cases of asymterical quotation marks
    for line in wikitext.split("\n"):
        if line.count("«") > line.count("»"):
            for match in re.finditer(r"(?!«[^»«]+»)(«[^»«]+)", line):
                excerpt = match.group(1).split("[[")[0]
                if excerpt.strip() == "«":
                    excerpt = context_words(line[:match.start()], True) + excerpt
                output.append(clean_wikitext(excerpt))
        elif line.count("«") < line.count("»"):
            for match in re.finditer(r"(?!»[^»«]+«)(»[^»«]+)", line[::-1]):
                excerpt = match.group(1)[::-1]
                excerpt = excerpt.split("]]")[-1]
                if excerpt.strip() == "»":
                    # `match` is on the reversed line: the text that follows
                    # the mark in the real line is what precedes it there
                    following = line[::-1][:match.start()][::-1]
                    excerpt = excerpt + context_words(following, False)
                output.append(clean_wikitext(excerpt))

    # reduce the displayed output to the minimum necessary
    for index, item in enumerate(output):
        if item[0] == "«":
            if len(item) > 30:
                output[index] = item[:29]
        else:
            if len(item) > 30:
                output[index] = item[-29:]

    return output


honorifics_blacklist, most_words_list, Persian_words_list, wiki_titles_list, slang_list, profanity_pat = [], [], [], [], [], []
user_provided_blacklist = {}


# ---------------------------------------------------------------------------
# Loading the reference data
# ---------------------------------------------------------------------------

def spelling_variants(entry: str, as_regex: bool) -> list[str]:
    """Generates alternate forms of a blacklist entry:

    * if it contains `?` (regex for "the previous character is optional"),
      the forms with and without that character;
    * if it contains Persian ی or ک, the forms in which they are replaced by
      the Arabic ي and ك (people often type those by mistake).

    Args:
        entry (str): An entry of the blacklist
        as_regex (bool): If True, also generate one regex form that matches
            both spellings at once, e.g. `[کك]` (for entries used in regexes)

    Returns:
        list[str]: The variants (may contain duplicates of each other, but
        never the entry itself unless it has no special characters)
    """
    variants = []

    if '?' in entry:
        position = entry.find('?')
        variants.append(entry.replace('?', ''))
        # drop the optional character together with the question mark
        variants.append(entry[:position - 1] + entry[position + 1:])

    if 'ی' in entry or 'ک' in entry:
        variants.append(entry.replace('ی', 'ي'))
        variants.append(entry.replace('ک', 'ك'))
        variants.append(entry.replace('ک', 'ك').replace('ی', 'ي'))
        if as_regex:
            variants.append(entry.replace('ک', '[کك]').replace('ی', '[یي]'))

    return variants


def _is_comment_or_heading(line: str) -> bool:
    return line.strip()[0:1] in ['#', '=']


def parse_blacklist(blacklist_text: str) -> tuple[list[str], dict]:
    """Parses the wikitext of the user provided blacklist page.

    The format is line based:
    * lines starting with `#` or `=` are comments and section headings;
    * lines starting with `*` are forbidden honorifics (regex fragments);
    * lines starting with a space and containing `||` are
      `misspelling || correction` pairs.

    Args:
        blacklist_text (str): Content of the blacklist file

    Returns:
        tuple: (honorific patterns, dict of misspelling -> correction). Both
        include the Arabic ي/ك variants of each entry.
    """
    honorifics = []
    honorific_variants = []
    misspellings = {}
    misspelling_variants = {}

    blacklist_text = blacklist_text.replace('\\(', '(').replace('\\)', ')')

    for line in blacklist_text.split('\n'):
        if _is_comment_or_heading(line):
            continue

        if line.strip()[0:1] == '*':
            honorific = line.split('||')[0].replace('*', '').strip()
            honorifics.append(honorific)
            for variant in spelling_variants(honorific, as_regex=True):
                if variant not in honorific_variants:
                    honorific_variants.append(variant)

        elif line.startswith(' ') and '||' in line:
            misspelling, correction = line.split('||')[0:2]
            misspelling = misspelling.strip()
            correction = correction.strip()
            misspellings[misspelling] = correction
            for variant in spelling_variants(misspelling, as_regex=False):
                misspelling_variants.setdefault(variant, correction)

    # Variants never override entries listed explicitly.
    for variant in honorific_variants:
        if variant not in honorifics:
            honorifics.append(variant)
    for variant, correction in misspelling_variants.items():
        if variant not in misspellings:
            misspellings[variant] = correction

    return honorifics, misspellings


def load_ref_data(data_dir: Path = DATA_DIR,
                  blacklist_text: Optional[str] = None,
                  whitelist_text: Optional[str] = None) -> ReferenceData:
    """Loads all reference data from the data directory.

    The blacklist and whitelist files are refreshed from the wiki by
    `update_ref_data`, so they change over time. Tests can pin them by passing
    their content directly instead of reading the files.

    Args:
        data_dir (Path): Directory of the data files
        blacklist_text (str, optional): Content to use instead of
            `user_provided_blacklist.txt`.
        whitelist_text (str, optional): Content to use instead of
            `user_provided_whitelist.txt`.

    Returns:
        ReferenceData: The loaded data
    """
    def read(file_name: str) -> str:
        return (Path(data_dir) / file_name).read_text(encoding="utf-8")

    honorifics, misspellings = parse_blacklist(
        read('user_provided_blacklist.txt') if blacklist_text is None else blacklist_text)

    slang_patterns = []
    for line in read('slang_regex.txt').split('\n'):
        if _is_comment_or_heading(line):
            continue
        if line.strip().startswith('*'):
            slang_patterns.append(re.sub(r'^\*', '', line))

    whitelist = read('user_provided_whitelist.txt') if whitelist_text is None else whitelist_text
    whitelist = whitelist.replace('* ', '').replace('*', '').replace('\r', '').strip()
    common_words = read('most_word_dict.txt').replace('\r', '') + '\n' + whitelist

    return ReferenceData(
        honorific_patterns=honorifics,
        known_misspellings=misspellings,
        common_words=frozenset(common_words.split('\n')),
        dictionary_words=frozenset(read('Persian_word_dict.txt').replace('\r', '').split('\n')),
        wiki_titles=frozenset(read('wiki_titles_dict.txt').replace('\r', '').split('\n')),
        slang_patterns=slang_patterns,
        profanity_patterns=[read('profanity_regex.txt').strip()],
        past_verbs_pattern=read('verbs_past.txt').strip(),
        present_verbs_pattern=read('verbs_present.txt').strip(),
    )


# ---------------------------------------------------------------------------
# Stage 1: structural checks on the wikitext
# ---------------------------------------------------------------------------

def find_wikitext_syntax_errors(wikitext: str) -> tuple[list[str], list[str]]:
    """Looks for unbalanced wikitext constructs. Content of `<nowiki>`, `<pre>`
    etc. and HTML comments is ignored.

    Args:
        wikitext (str): Wikitext of a page

    Returns:
        tuple: (syntax errors, unbalanced quotation marks). The first item is
        a list of short descriptions, e.g. `{{` for an unclosed template. The
        second is a list of text excerpts from `find_asymmetrical_quotation_marks`.
    """
    errors = []

    text = _NON_PROSE_TAGS_REGEX.sub('', wikitext)
    text = text.replace('%7B%7B', '{{').replace('%7D%7D', '}}')
    text = _HTML_COMMENT_REGEX.sub('', text)

    # Quotation marks are checked before template parameters are removed,
    # because the parameter syntax would otherwise hide some of the text.
    unbalanced_quotes = find_asymmetrical_quotation_marks(text)

    # {{{parameter}}} is only valid inside templates, never in an article.
    # Removing it repeatedly takes care of nested ones.
    without_parameters = text
    for _ in range(3):
        without_parameters = _TEMPLATE_PARAMETER_REGEX.sub('', without_parameters)
    if without_parameters != text:
        errors.append('استفاده از متغییر الگو مانند {{{ }}} در مقاله')

    for opening, closing in (('{{', '}}'), ('[[', ']]')):
        if without_parameters.count(opening) > without_parameters.count(closing):
            errors.append(opening)
        if without_parameters.count(opening) < without_parameters.count(closing):
            errors.append(closing)

    if without_parameters.count("<!--") != without_parameters.count("-->"):
        errors.append('<!-- یکی از علامت‌های شروع یا پایان توضیح وجود ندارد -->')

    return errors, unbalanced_quotes


# ---------------------------------------------------------------------------
# Stage 2: extracting prose and words
# ---------------------------------------------------------------------------

@dataclass
class PreparedText:
    """The prose of a page, ready for the checks.

    Attributes:
        prose: Persian text without diacritics. Still has « » and parentheses.
        words: Distinct words to check, sorted. Words that are fully vocalized
            (Arabic quotations) and words of the page title are excluded.
        prose_with_links: Like `prose`, but with the displayed text of
            wikilinks. Used by the checks for listed words and patterns.
        word_counts: How many times each word occurs in the prose.
        vocalized_words: Words with many diacritics, which are Arabic
            quotations and are not checked (diacritics removed).
    """
    prose: str
    words: list
    word_counts: Counter
    vocalized_words: list
    prose_with_links: str = ""


def find_vocalized_words(text: str, minimum_marks: int = 3) -> list[str]:
    """Finds words with many diacritics/hamza-like letters, which is typical of
    Arabic quotations (Quran, hadith, ...) and not of Persian prose.

    Args:
        text (str): Persian text that still has its diacritics
        minimum_marks (int): How many diacritics + hamza-like letters make a
            word vocalized.

    Returns:
        list[str]: The vocalized words, without their diacritics
    """
    result = []
    for token in _VOCALIZED_TOKEN_REGEX.findall(text):
        token = token.strip()
        without_diacritics = re.sub(r"([" + _DIACRITICS + r"])+", '', token)
        without_marks = re.sub(r"([" + _HAMZA_LIKE + r"])+", '', without_diacritics)
        mark_count = len(token) - len(without_marks.strip())
        if mark_count >= minimum_marks and without_diacritics not in result:
            result.append(without_diacritics)
    return result


def _strip_links(text: str) -> str:
    """Replaces wikilinks by their displayed text. Links with a namespace or
    interwiki prefix (files, categories, other wikis, ...) are dropped
    altogether, because their content is not prose."""
    def replace(match):
        target, _, label = match.group(1).partition('|')
        if ':' in target:
            return ' '
        return ' ' + (label or target).split('|')[-1] + ' '
    return re.sub(r'\[\[([^\[\]]*?)\]\]', replace, text)


def extract_prose(wikitext: str, keep_link_text: bool = False) -> str:
    """Strips everything that is not Persian prose from wikitext: templates,
    links, tags, URLs, categories, Latin text, digits and punctuation.

    Args:
        wikitext (str): Wikitext of a page
        keep_link_text (bool): Keep the displayed text of ordinary wikilinks
            instead of dropping the links (files and categories are always
            dropped).

    Returns:
        str: Persian words separated by single spaces. Diacritics are kept,
        and so are parentheses and « ».
    """
    text = _NON_PROSE_TAGS_REGEX.sub('', wikitext)
    text = _strip_links(text) if keep_link_text else re.sub(r'\[\[[^\[]*?\]\]', ' ', text)
    # sections explicitly marked as Arabic, English, ... via templates
    text = re.sub(r'\{\{(?:عربی|شروع عربی|آغاز عربی)\}\}([\s\S]*?)\{\{(?:پایان عربی)\}\}', '', text)
    text = re.sub(r'\{\{(?:به .+?|به انگلیسی|انگلیسی|عربی|حدیث|به عربی|به اردو|اردو|lang\-[au]r)[\s\S]*?\}\}', '', text)
    text = re.sub(r'\[\[[^\]]\]\]', '', text)
    text = _UNUSUAL_SPACES_REGEX.sub(' ', text)
    text = re.sub(r'\/\/.*?(?=[\s\n\|\}\]<]|$)', ' ', text)  # URLs
    text = re.sub(r'(\|.*?\=)', ' ', text)                   # template parameter names
    text = re.sub(r'\[\[رده\:.*?\]\]', ' ', text)
    text = re.sub(r'(\{\{.*?\}\})', ' ', text)               # templates
    text = re.sub(r'(\{\{.*?\|)', ' ', text)
    text = re.sub(r'(\<.*?\>)', ' ', text)                   # HTML tags
    text = text.replace('\r', '')
    text = _PUNCTUATION_REGEX.sub(' ', text)
    text = _NOT_PROSE_REGEX.sub('', text)                    # anything else
    return re.sub(r"[\s]{2,}", ' ', text)


def title_variants(page_title: str) -> set[str]:
    """Words that appear in the title of the page, in the forms they are likely
    to appear in the text (with plural and possessive endings, with/without
    ZWNJ). The title is the subject of the page and is not spell checked.

    Args:
        page_title (str): Title of the page

    Returns:
        set[str]: Words to exclude from checks
    """
    plain_title = _TITLE_PUNCTUATION_REGEX.sub(' ', page_title)
    variants = [
        plain_title.strip(),
        page_title.replace(ZWNJ, ''),
        page_title.replace(ZWNJ, ' '),
        page_title + ZWNJ + 'ها',
        page_title + ZWNJ + 'های',
        page_title + ZWNJ + 'هایی',
        page_title + 'ی',
    ]
    return set(' '.join(variants).strip().split(' '))


def prepare_text(wikitext: str, ignore_pattern: str, page_title: str) -> PreparedText:
    """Extracts the prose and the words to check from wikitext.

    Args:
        wikitext (str): Wikitext of a page
        ignore_pattern (str): Regex alternation of strings that must not be
            considered when collecting words (blacklisted words are reported
            by their own checks, so they are not checked again as words)
        page_title (str): Title of the page

    Returns:
        PreparedText: The prose and its words
    """
    text = extract_prose(wikitext)
    vocalized_words = find_vocalized_words(text)
    prose = _ALL_MARKS_REGEX.sub('', text)

    text = prose.replace('»', ' ').replace('«', ' ')
    text = re.sub(r"[\(\)]", ' ', text)
    text = re.sub(r"[\s]{2,}", ' ', text)
    text = re.sub(r'(\s)' + ignore_pattern + r'(\s)', ' ', ' ' + text + ' ')

    all_words = text.strip().split(' ')
    excluded = set(vocalized_words) | title_variants(page_title)
    words = sorted(set(all_words) - excluded)
    prose_with_links = _ALL_MARKS_REGEX.sub('', extract_prose(wikitext, keep_link_text=True))
    return PreparedText(prose, words, Counter(all_words), vocalized_words, prose_with_links)


# ---------------------------------------------------------------------------
# Stage 3: pattern checks on the prose
# ---------------------------------------------------------------------------

def make_finding(issue_type: IssueType, word: str, suggestions: Iterable[str] = (),
                 cleaned_word: Optional[str] = None) -> dict:
    """Creates a finding in the format that the gadget expects.

    Args:
        issue_type (IssueType): Kind of the problem
        word (str): The problematic text
        suggestions (Iterable[str]): Suggested replacements
        cleaned_word (str, optional): `word` without affixes, which the
            gadget uses to find the text on the screen. Omitted if None.

    Returns:
        dict: The finding
    """
    finding = {"type": issue_type, "word": word}
    if cleaned_word is not None:
        finding["cleaned_word"] = cleaned_word
    finding["suggestions"] = list(suggestions)
    return finding


def _cleaned_word(word: str) -> str:
    """`word` without affixes, in the form the gadget uses to find it on screen."""
    cleaned = remove_affixes(word)
    if '|' in cleaned:
        cleaned = cleaned.split('|')[1]
    return cleaned


def find_listed_words(candidates: Iterable[str], issue_type: IssueType, text: str,
                      page_title: str,
                      suggestions_for: Callable[[str], list] = lambda word: []) -> list[dict]:
    """Reports the candidate words that occur in `text` as whole,
    space-delimited words (or phrases) and are not part of the page title.

    Args:
        candidates (Iterable[str]): Words/phrases to look for
        issue_type (IssueType): Type of the findings
        text (str): Prose, in which words are separated by single spaces
        page_title (str): Title of the page
        suggestions_for: Function that returns suggestions for a candidate

    Returns:
        list[dict]: Findings, in the order of the candidates
    """
    padded_text = ' ' + text + ' '
    padded_title = ' ' + page_title + ' '
    findings = []
    for word in candidates:
        padded_word = ' ' + word + ' '
        if padded_word in padded_text and padded_word not in padded_title:
            findings.append(make_finding(issue_type, word, suggestions_for(word), _cleaned_word(word)))
    return findings


def find_pattern_matches(patterns: Iterable[str], issue_type: IssueType, text: str,
                         spellchecker=suggest) -> tuple[list[dict], list[str]]:
    """Reports the (space-delimited) words in `text` that match regexes, e.g.
    slang or profanity patterns. Suggestions come from the spell checker.

    Args:
        patterns (Iterable[str]): Regexes
        issue_type (IssueType): Type of the findings
        text (str): Prose, in which words are separated by single spaces
        spellchecker: Object with `valid(word)` and `suggest(word)` functions

    Returns:
        tuple: (findings, matched words). The words are returned so that they
        are not reported again as typos.
    """
    padded_text = ' ' + text + ' '
    findings = []
    matched_words = []
    for pattern in patterns:
        for match in re.findall(re.compile(pattern, re.MULTILINE | re.UNICODE), text):
            # with several capture groups, findall returns tuples
            word = (match if isinstance(match, str) else match[0]).strip()
            if not word or word in matched_words:
                continue
            if ' ' + word + ' ' not in padded_text:
                continue
            suggestions = []
            try:
                if not spellchecker.valid(word):
                    suggestions = spellchecker.suggest(word)
            except Exception:
                log.warning("Spell checker failed for %s", word)
            matched_words.append(word)
            findings.append(make_finding(issue_type, word, suggestions, _cleaned_word(word)))
    return findings, matched_words


def remove_affixes(word: str) -> str:
    """Removes certain affixes from a word

    Args:
        word (str): A word

    Returns:
        str: The word after removing its affixes
    """
    original_word = None

    # remove pluralization + possessive suffixes
    stem = re.sub(r'‌?های(م|ت|ش|مان|تان|شان)$', '', word)

    # remove word-linking particles
    stem = re.sub(r'‌?های?ی?$', '', stem)

    # remove superlative-making suffixes
    stem = re.sub(r'‌?تر(ها|ین‌?ها|ین|)(ی|)$', '', stem)

    # remove attached auxiliary verbs
    stem = re.sub(r'‌?(است|بود|شد)$', '', stem)

    # remove a certain placement suffixes
    stem = re.sub(r'‌?(گذاری|گاه)$', '', stem)

    # remove singular possessive affixes
    stem = re.sub(r'‌?(ای|ام|ات|اید|اش|مان|تان|شان)$', '', stem)

    # remove partial affixes only if an affix wasn't removed already
    if stem == word:
        stem = re.sub(r'‌?(یی|ست|ند)$', '', stem)

    # remove attached affixes only if an affix wasn't removed already
    if stem == word:
        original_word = stem
        stem = re.sub(r'(م|ت|ش|ان|ی|یم|ید)$', '', stem)

    # remove certain prefixes
    if stem == word:
        stem = re.sub(r'^(نا|غیر|بی|با|در|بر|پر)‌?', '', stem)

    stem = stem.strip()

    if original_word and original_word != stem:
        stem = stem + "|" + stem.strip()

    return stem


# ---------------------------------------------------------------------------
# Stage 4: word checks
# ---------------------------------------------------------------------------

def find_unknown_words(words: Iterable[str], known_words: Iterable[str],
                       past_verbs_pattern: str = "(?!)",
                       present_verbs_pattern: str = "(?!)") -> list[str]:
    """Returns the words that cannot be explained by `known_words`. A word is
    explained (and therefore not returned) if:

    * it is in `known_words`; or
    * it consists entirely of a conjugated verb (past or present); or
    * it is a known word with affixes (plural, possessive, ...) attached; or
    * it is a known word once ZWNJ characters are removed.

    Args:
        words (Iterable[str]): Words to check
        known_words (Iterable[str]): Words that are known to be fine
        past_verbs_pattern (str): Regex alternation of past verb stems
        present_verbs_pattern (str): Regex alternation of present verb stems

    Returns:
        list[str]: The unknown words, in the original order
    """
    unknown = []
    for word in words:
        if word in known_words:
            continue

        # What remains of the word if all past-verb conjugation is removed?
        # Known limitation: re.sub is neither anchored nor aware of word
        # boundaries, so unrelated verb fragments can add up to cover a whole
        # word (e.g. سر+پری+ده), and endings are tried in a fixed order
        # ("ی" before "یم") that can leave a stray "م" behind. Kept as it was.
        remainder = re.sub(
            r'(ب|ن|م|می|نمی|)' + ZWNJ + '?' + past_verbs_pattern
            + '(ه|)' + ZWNJ + '?(بوده?|شده?|می' + ZWNJ + 'شود?|)'
            + '(م|ی|یم|ید|ند|ام|ای|است|ایم|اید|اند|)', '', word)
        if not remainder.replace(ZWNJ, '').strip():
            continue

        # ... and if all present-verb conjugation is removed?
        remainder = re.sub(
            r'(ب|ن|م|می|نمی|)' + ZWNJ + '?' + present_verbs_pattern
            + r'(م|ی|یم|ید|ند|)', '', word)
        if not remainder.replace(ZWNJ, '').strip():
            continue

        stem = remove_affixes(word).split('|')[0]
        if word != stem:
            if stem in known_words or stem + 'ن' in known_words:
                continue

        without_zwnj = word.replace(ZWNJ, '').strip()
        if word != without_zwnj and without_zwnj in known_words:
            continue

        unknown.append(word)
    return unknown


def is_compound_of_known_words(word: str, ref: ReferenceData) -> bool:
    """Whether a ZWNJ-joined word is made of parts that are known words,
    e.g. کتاب‌خانه. Words that start/end with a ZWNJ or contain two of them in
    a row are malformed, and are never considered compounds.

    Args:
        word (str): A word
        ref (ReferenceData): Reference data

    Returns:
        bool: True if the word is a valid compound
    """
    if ZWNJ not in word or ZWNJ + ZWNJ in word or word[0] == ZWNJ or word[-1] == ZWNJ:
        return False
    parts = word.split(ZWNJ)
    verbs = (ref.past_verbs_pattern, ref.present_verbs_pattern)
    if not find_unknown_words(parts, ref.common_words, *verbs):
        return True  # every part is a common word
    return not find_unknown_words(parts, ref.dictionary_words, *verbs)


def find_word_issues(prepared: PreparedText, ref: ReferenceData, page_title: str,
                     already_reported: Iterable[str] = (),
                     spellchecker=suggest) -> tuple[list[dict], list[dict]]:
    """Runs the word checks (stage 4) on the words of a page.

    Args:
        prepared (PreparedText): The words and their frequencies
        ref (ReferenceData): Reference data
        page_title (str): Title of the page
        already_reported (Iterable[str]): Words that other checks (slang,
            profanity) reported, which must not be reported as typos too
        spellchecker: Object with `valid`, `suggest` functions

    Returns:
        tuple: (nonstandard character findings, typo findings)
    """
    already_reported = set(already_reported)
    verbs = (ref.past_verbs_pattern, ref.present_verbs_pattern)

    # a. Nonstandard characters are wrong whatever the word is, so they are
    #    checked first, and the dictionaries are not consulted for them.
    nonstandard_words = [w for w in prepared.words if NONSTANDARD_CHARACTER_REGEX.search(w)]
    nonstandard_set = set(nonstandard_words)
    nonstandard_findings = [
        make_finding(IssueType.NONSTANDARD_CHARACTER, word,
                     [normalize_persian_characters(word)], _cleaned_word(word))
        for word in nonstandard_words
        if ' ' + word + ' ' not in ' ' + page_title + ' '
    ]

    # b. Dictionaries
    candidates = [w for w in prepared.words if w not in nonstandard_set]
    candidates = find_unknown_words(candidates, ref.common_words, *verbs)
    candidates = find_unknown_words(candidates, ref.dictionary_words, *verbs)
    candidates = [w for w in candidates if w not in ref.wiki_titles]
    candidates = [w for w in candidates if w not in already_reported]

    # c. Rare words and compounds
    candidates = [
        w for w in candidates
        if w.strip()
        and prepared.word_counts[w] <= 4  # a word used often is probably deliberate
        and not is_compound_of_known_words(w, ref)
    ]

    # d. Hunspell
    typo_findings = []
    for word in candidates:
        if spellchecker.valid(word):
            continue
        suggestions = list(spellchecker.suggest(word))
        spaced = suggest_spaced_conjunction(word, spellchecker)
        if spaced:
            suggestions.append(spaced)
        if ' ' + word + ' ' not in ' ' + page_title + ' ':
            typo_findings.append(make_finding(IssueType.TYPO, word, suggestions, _cleaned_word(word)))

    return nonstandard_findings, typo_findings


# ---------------------------------------------------------------------------
# Putting it all together
# ---------------------------------------------------------------------------

def is_excluded_page(page_title: str) -> bool:
    """Discussion pages in the Wikipedia namespace (requests for comments,
    the village pump, noticeboards, subpages) are not proofread, except for
    the pages dedicated to testing the gadget.

    Args:
        page_title (str): Title of the page

    Returns:
        bool: True if the page must not be proofread
    """
    test_pages = [
        "ویکی\u200cپدیا:اشتباه\u200cیاب/تست",
        "ویکی\u200cپدیا:اشتباه\u200cیاب/تمرین",
        "ویکی\u200cپدیا:اشتباه\u200cیاب/عیب\u200cیابی",
    ]
    is_discussion = (
        "نظرخواهی" in page_title
        or "قهوه\u200cخانه" in page_title
        or "تابلو" in page_title
        or "/" in page_title
    )
    return is_discussion and "ویکی\u200cپدیا:" in page_title and page_title not in test_pages


def find_issues(page_title: str, wikitext: str, html: str,
                ref: Optional[ReferenceData] = None, spellchecker=suggest):
    """Finds all issues of a page.

    Args:
        page_title (str): Title of the page
        wikitext (str): Wikitext of the page
        html (str): Rendered HTML of the page (used to find ambiguous links)
        ref (ReferenceData, optional): Reference data. Loaded if not given.
        spellchecker: Object with `valid`, `suggest` functions

    Returns:
        list[dict]: The findings; or a dict with an `error` key if the page
        must not or cannot be proofread.
    """
    if is_excluded_page(page_title):
        return {"error": "not supposed to work on RfCs"}

    # Spaces around link boundaries and pipes would make the text of a link
    # differ from what is displayed on the page.
    page_text = wikitext.replace("[[ ", "[[").replace("[[ ", "[[") \
        .replace(" ]]", "]]").replace(" ]]", "]]")
    page_text = page_text.replace(" |", "|").replace(" |", "|")
    if not page_text.strip():
        return {"error": "the page couldn't be retrieved"}

    if ref is None:
        ref = load_ref_data()

    def by_word(findings):
        return sorted(findings, key=lambda finding: finding["word"])

    findings = []

    ignorable = list(ref.honorific_patterns) + list(ref.known_misspellings)
    ignore_pattern = "(" + "|".join(ignorable) + ")" if ignorable else "(?!)"
    prepared = prepare_text(page_text, ignore_pattern, page_title)
    syntax_errors, unbalanced_quotes = find_wikitext_syntax_errors(page_text)

    # Stage 3. Text inside « » is a quotation and is exempt from some checks.
    # Entries may contain parentheses (e.g. "(ص)"), but "(word)" must also
    # match the entry `word`. So each text is searched in two forms, with the
    # parentheses kept and with them replaced by spaces, joined by a newline
    # so that no phrase can match across the seam.
    def both_forms(text):
        return text + "\n" + re.sub(r"[()]", " ", text)

    def without_quotations(text):
        return re.sub(r"«[^»]+»", " ", text)

    prose_with_links = prepared.prose_with_links
    prose_without_quotations = both_forms(without_quotations(prose_with_links))
    prose_without_quote_marks = both_forms(prose_with_links.replace("»", " ").replace("«", " "))
    # Honorifics are not looked for in links: the text of a link is the title
    # of a page (e.g. [[مسجد امام اصفهان]]), not a way of addressing someone.
    honorific_prose = both_forms(without_quotations(prepared.prose))

    findings += by_word(find_listed_words(
        ref.honorific_patterns, IssueType.FORBIDDEN_HONORIFIC,
        honorific_prose, page_title))
    slang_findings, slang_words = find_pattern_matches(
        ref.slang_patterns, IssueType.INFORMAL_PHRASE, prose_without_quotations, spellchecker)
    findings += by_word(slang_findings)
    profanity_findings, profanity_words = find_pattern_matches(
        ref.profanity_patterns, IssueType.SUSPECTED_PROFANITY, prose_without_quotations, spellchecker)
    findings += by_word(profanity_findings)
    findings += by_word(find_listed_words(
        ref.known_misspellings, IssueType.KNOWN_MISSPELLING, prose_without_quote_marks,
        page_title, lambda word: [ref.known_misspellings[word]]))

    # Wikitext structure
    findings += [make_finding(IssueType.WIKITEXT_SYNTAX, error) for error in syntax_errors]
    findings += [make_finding(IssueType.MISSING_QUOTATION_MARK, excerpt) for excerpt in unbalanced_quotes]

    # Stage 4
    nonstandard_findings, typo_findings = find_word_issues(
        prepared, ref, page_title, slang_words + profanity_words, spellchecker)
    findings += by_word(nonstandard_findings)
    findings += process_ambiguous_links(html)
    findings += by_word(typo_findings)

    return findings


# How the gadget displays each type of finding.
ISSUE_TYPE_DISPLAY = {
    IssueType.FORBIDDEN_HONORIFIC: {
        "color": "#9191ff", "title": "القاب ممنوع", "autofix": True, "syntax": False},
    IssueType.TYPO: {
        "color": "#ffc891", "title": "اشتباه تایپی", "autofix": True, "syntax": False},
    IssueType.KNOWN_MISSPELLING: {
        "color": "#ff9191", "title": "غلط املائی", "autofix": True, "syntax": False},
    IssueType.WIKITEXT_SYNTAX: {
        "color": "#ff00e7", "title": "ویکی\u200cکد اشتباه", "autofix": False, "syntax": True},
    IssueType.NONSTANDARD_CHARACTER: {
        "color": "#68ff00", "title": "نویسهٔ غیراستاندارد (نیازمند ابرابزار)", "autofix": True, "syntax": False},
    IssueType.INFORMAL_PHRASE: {
        "color": "#fff300", "title": "عبارت غیررسمی", "autofix": True, "syntax": False},
    IssueType.SUSPECTED_PROFANITY: {
        "color": "#a4a4a4", "title": "مشکوک به فحاشی", "autofix": False, "syntax": False},
    IssueType.MISSING_QUOTATION_MARK: {
        "color": "#bafce9", "title": "نویسهٔ « یا » ناموجود", "autofix": False, "syntax": True},
    IssueType.AMBIGUOUS_LINK: {
        "color": "#fadbd8", "title": "پیوند ابهام\u200cدار", "autofix": "D", "syntax": False},
}


def generate_output(result) -> dict:
    """Wraps the findings in the object that the gadget expects.

    Args:
        result: List of findings (or an error dict) from `find_issues`

    Returns:
        dict: Findings, plus the display properties of each type
    """
    return {
        "result": result,
        "types": {str(int(issue_type)): display
                  for issue_type, display in ISSUE_TYPE_DISPLAY.items()},
        "version": "1.0.1",
    }


def run(page_title: str) -> str:
    """Proofreads a Wikipedia page and returns possible issues

    Args:
        page_title (str): Title of the Wikipedia page

    Returns:
        str: Output of the proofreading in JSON format
    """
    # TODO: update the JS side so it doesn't reference "Botupdate" anymore
    ref = load_ref_data()

    page_title = page_title.replace("_", " ")
    wikitext = "\n" + (get_page_wikitext(page_title) or "") + "\n"
    html = get_page_html(page_title)
    result = find_issues(page_title, wikitext, html, ref)
    output = generate_output(result)

    return json.dumps(output, ensure_ascii=False)


if __name__ == "__main__":
    print(run(sys.argv[1]))
