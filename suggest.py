#!/usr/bin/env python3
# -*- coding: utf-8  -*-
#
# Huji (User:Huji), 2025
#
# Distributed under the terms of the MIT license.
import logging
import os
from functools import lru_cache

log = logging.getLogger('logger')

# Why Hunspell couldn't be loaded (None if it could). Without Hunspell no word
# is ever reported as a typo, so this is made visible instead of silent.
hunspell_error = None

try:
    import hunspell

    hunspell_available = True
except Exception as error:
    hunspell_available = False
    hunspell_error = repr(error)
    log.error("Hunspell is not available, so typos will NOT be reported: %s",
              hunspell_error)


DICTIONARY_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dict")


@lru_cache(maxsize=1)
def _get_hunspell():
    """Creates the Hunspell object once, since loading the dictionary is slow
    (it used to be loaded again for every single word)."""
    return hunspell.HunSpell(
        os.path.join(DICTIONARY_DIR, "fa_IR.dic"),
        os.path.join(DICTIONARY_DIR, "fa_IR.aff"),
    )


def suggest(word: str) -> list[str]:
    """Using the Persian hunspell dictionary, suggest alternative words that
    are similar in spelling to the provided word. The provided words doesn't
    have to be in the dictionary. If hunspell module is not installed, this
    function will return an empty list.

    Args:
        word (str): Provided words

    Returns:
        list[str]: A list of words
    """
    if hunspell_available is False:
        return []

    return _get_hunspell().suggest(word)


def valid(word: str) -> bool:
    """Using the Persian hunspell dictionary, determines if the provided
    word is valid (i.e., exists in the dictionary). If hunspell modue is
    not installed, this function will return True for any input.

    Args:
        word (str): Provided words

    Returns:
        bool: True or False
    """
    if hunspell_available is False:
        return True

    return _get_hunspell().spell(word)


if __name__ == "__main__":
    print(valid("ثیت"))
