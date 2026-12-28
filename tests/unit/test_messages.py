"""
The engine's sentences read as English and carry what a host translates them by.

Tests askalot_qml.messages:
- a sentence is its formatted English text and keeps its msgid and variables,
  a nested sentence included
- it survives pickling and copying with both, a value holding a percent sign
  included: rebuilding from the formatted text would format it a second time
- it cannot translate itself: the engine has no locale
- TRANSLATIONS_DIR holds one catalog per translated language, and every catalog
  translates a sentence the engine marks

These unit tests load no catalog tool: the engine ships its translations as data
for a host, and reads none itself.
"""

import copy
import pickle

import pytest
from askalot_qml.messages import N_, TRANSLATIONS_DIR, Sentence
from askalot_qml.models import WARNING_TYPE_LABELS

pytestmark = pytest.mark.unit


def _refusal() -> Sentence:
    return Sentence("Refused (%(reason)s)", reason=Sentence("the value %(value)s", value="100%"))


class TestSentence:
    def test_it_is_its_english_text_and_keeps_its_msgid(self):
        refusal = _refusal()
        assert refusal == "Refused (the value 100%)" and isinstance(refusal, str)
        assert refusal.msgid == "Refused (%(reason)s)"
        assert refusal.variables["reason"].msgid == "the value %(value)s"
        assert not hasattr(refusal, "in_locale")

    @pytest.mark.parametrize("again", [lambda s: pickle.loads(pickle.dumps(s)), copy.deepcopy])
    def test_it_survives_a_copy_with_what_translates_it(self, again):
        kept = again(_refusal())
        assert kept == "Refused (the value 100%)" and type(kept) is Sentence
        assert kept.msgid == "Refused (%(reason)s)"
        assert kept.variables["reason"].variables == {"value": "100%"}

    def test_a_marked_msgid_is_returned_as_it_is(self):
        assert N_("Code block error") == "Code block error"


def test_the_translations_lie_beside_the_code():
    catalogs = {po.parent.parent.name: po.read_text(encoding="utf-8") for po in TRANSLATIONS_DIR.glob("*/LC_MESSAGES/messages.po")}
    assert set(catalogs) == {"de", "es", "fr", "hu"}
    for language, catalog in catalogs.items():
        assert f'msgid "{WARNING_TYPE_LABELS["codeblock"]}"' in catalog, language
