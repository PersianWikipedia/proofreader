This repository hosts the code for the backend API of the proofreader Gadget used on Persian Wikipedia (also known as اشتباه‌یاب). You can read more about the gadget on [وپ:اشتباه‌یاب on Persian Wikipedia](https://fa.wikipedia.org/wiki/ویکی‌پدیا:اشتباه‌یاب)

## Develop

For local development and testing, create a python virtual envinroment and install the required packages. If you use the name `venv` for the virtual environment directory, it will be ignored by git.

```
python -m venv venv
. ./venv/bin/activate
pip install -r Requirements.txt
```

## How the proofreader works

`proofread.run(title)` fetches the wikitext and HTML of a page, calls `find_issues()` and returns JSON that the gadget displays. `find_issues()` works in four stages (the same description is at the top of `proofread.py`):

1. **Structure checks** (`find_wikitext_syntax_errors`): unbalanced `{{ }}`, `[[ ]]`, `<!-- -->`, `{{{parameters}}}` in articles, and unbalanced Persian quotation marks `« »`.
2. **Text extraction** (`prepare_text`): templates, links, tags, URLs, Latin text, digits and punctuation are stripped (`extract_prose`), leaving Persian prose. Words with many diacritics (Arabic quotations) and the words of the page title are excluded from word checks.
3. **Pattern checks** on the prose, driven by the files in `data/`: forbidden honorifics, known misspellings (with their corrections), slang and profanity. Text inside `« »` is exempt from the honorific, slang and profanity checks.
4. **Word checks** (`find_word_issues`), for each distinct word, in this order:
   1. *Nonstandard characters*: a word containing Arabic ي/ك/ى, presentation forms (ﻛ, ﻳ, ...) or direction marks is always reported, with its normalized form as the suggestion (`سفير` → `سفیر`). This is a plain character test, so it never depends on dictionaries or word order.
   2. *Dictionaries* (`find_unknown_words`): a word is fine if it (or its stem after removing affixes such as `‌ها`, `‌تر`, `‌ام`) is in the common words or the large dictionary, if it is a conjugated verb, or if it is a known word once ZWNJ is removed. Words that are titles of Wikipedia pages are fine too.
   3. Words used more than four times, and ZWNJ compounds whose parts are all known (`is_compound_of_known_words`), are assumed to be deliberate.
   4. What is left is given to Hunspell; words it rejects are reported as typos with Hunspell's suggestions (plus a "prefix + space + word" suggestion where applicable, see `suggest_spaced_conjunction`).

Each finding is a dict with `type` (an `IssueType`), `word`, `suggestions` and, for most types, `cleaned_word` (the word without affixes, used by the gadget to locate it on screen). `IssueType` values are shared with the JavaScript gadget, so do not renumber them. Findings are sorted by word within each type, so the output is deterministic.

### Reference data

`load_ref_data()` builds a `ReferenceData` object from the `data/` directory. It is passed explicitly to the checks (there are no module-level globals), so tests can build a small one in memory.

| File | Content |
| --- | --- |
| `user_provided_blacklist.txt` | Wikitext of a page on Persian Wikipedia. `*` lines are forbidden honorifics, lines starting with a space are `misspelling \|\| correction`, `#` and `=` lines are ignored. For every entry with `ی`/`ک`, the variants with Arabic `ي`/`ك` are added automatically (`spelling_variants`). |
| `user_provided_whitelist.txt` | Words that are correct but are not in the dictionaries; added to the common words. |
| `most_word_dict.txt` | The most common words. |
| `Persian_word_dict.txt` | A large dictionary of Persian words. |
| `wiki_titles_dict.txt` | Words used in titles of Wikipedia pages. |
| `slang_regex.txt`, `profanity_regex.txt` | Regexes for colloquial wording and profanity. |
| `verbs_past.txt`, `verbs_present.txt` | Regex alternations of verb stems, used to recognize conjugated verbs. |

The blacklist and whitelist are refreshed from Wikipedia by `/update` (`update_ref_data`).

## Testing

The unit tests are in `tests/test_proofread.py`. They are grouped by the stage they cover and contain both positive cases (a problem must be found) and negative cases (correct text must be left alone). They run offline: reference data is built in memory and a fake spell checker replaces Hunspell, so Hunspell does not need to be installed. One test runs the pipeline in several processes with different `PYTHONHASHSEED` values to make sure the result does not depend on the (random) iteration order of sets.

```
python -m unittest discover -v
```

Tests that call the Wikipedia API are skipped unless you opt in with `RUN_NETWORK_TESTS=1 python -m unittest discover -v`.

## Dependency on hunspell (optional)

One of the packages is `hunspell` and on most machines, installing it requires installing an upstream package. For Linux machines, the requirement is called `libhunspell` and can be installed by running a command like `sudo apt install libhunspell-dev`

On Toolforge, installing hunspell requires a different set of steps which are already performed for the `persian-typos` tool project. They are documented below for reference. First, you need to build hunspell from source:

```
webservice python3.11 shell
wget https://github.com/hunspell/hunspell/releases/download/v1.7.2/hunspell-1.7.2.tar.gz
tar xf hunspell-1.7.2.tar.gz
cd hunspell-1.7.2
./configure
make
```

Next, you need to modify the virtual environment activation script to reference the location of dynamic libraries (a.k.a `LD_LIBRARY_PATH`), by editing `~/www/python/venv/bin/activate` to include the following:

```
LD_LIBRARY_PATH="/data/project/persian-typos/hunspell-1.7.2/src/hunspell/.libs"
export LD_LIBRARY_PATH
```

## Deploy

Only those with Maintainer access to the associated Toolforge tool can deploy or update this tool. The list of Maintainers is accessible at https://toolsadmin.wikimedia.org/tools/id/persian-typos

### Initial Setup

The code must be deployed as a webservice on the [Toolforge k8s cluster](https://wikitech.wikimedia.org/wiki/Help:Toolforge/Kubernetes). The Python source code (i.e. this repo) must be placed in `~/www/python/src` and the Python virtual environment must be created in `~/www/python/venv` for the code to run successfully as a webservice.

To simplify the process, a read-only clone of this repository can be found in `~/git/proofreader`. In the `~/git/proofreader` subdirectory, run `git pull` to pull the latest version of the code.

Copy the latest code from `~/git/proofreader` into the deployment directory `~/www/python/src`

Start the webservice using `toolforge webservice python3.11 start`

As new versions of Python are enabled on Toolforge, you may wish to `stop` the webservice and `start` it again using the newer versions of Python.

### Deploying Updates

On toolforge, become the tool account: `become persian-typos zsh`

In the `~/git/proofreader` subdirectory, run `git pull` to pull the latest version of the code.

Copy the latest code from `~/git/proofreader` into the deployment directory `~/www/python/src`

Restart the webservice by running `toolforge webservice restart`

Check to make sure the deployed code is working, e.g. by accessing [وپ:اشتباه‌یاب/تست on Persian Wikipedia](https://persian-typos.toolforge.org/check/وپ:اشتباه‌یاب/تست)

Note that webservice errors are logged in `~/uwsgi.log`
