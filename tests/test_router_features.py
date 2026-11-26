import math
import zlib

from ontofactory.router import features as F


def test_words_bigrams_char_ngrams():
    assert F.words("Fix the Price-List typo!") == ["fix", "the", "price", "list", "typo"]
    assert F.bigrams(["a", "b", "c"]) == ["a b", "b c"]
    assert F.char_ngrams("tax") == ["<tax", "tax>"]
    assert F.char_ngrams("ab") == ["<ab>"]


def test_feature_names_cover_text_labels_concepts_and_flags():
    names = F.feature_names("Discount approval", "A sales manager must approve it", ["Type: Bug"],
                            ["DocType:Quotation", "Role:Sales Manager"])
    for n in ("t:discount", "w:approve", "b:discount approval", "c:<dis", "c:ount", "label:bug",
              "concept:DocType:Quotation", "concept_cls:Role", "concepts:2", "flag:money", "flag:access"):
        assert n in names, n
    assert "flag:incident" not in names and "flag:question" not in names


def test_concept_count_bucket():
    assert "concepts:0" in F.feature_names("x")
    assert "concepts:3+" in F.feature_names("x", concepts=["A:1", "A:2", "A:3", "A:4"])


def test_flags_from_words_and_concepts():
    assert F.flags(["site", "is", "down"]) == ["incident"]
    assert F.flags([], ["Field:Sales Invoice.grand_total"]) == ["money"]
    assert F.flags([], ["Role:Stock User"]) == ["access"]
    assert F.flags(["fix", "the", "label"]) == []


def test_question_flag():
    assert "flag:question" in F.feature_names("How do refunds work")
    assert "flag:question" in F.feature_names("Refund window too short?")
    assert "flag:question" not in F.feature_names("Add a refund button")


def test_concept_ids_and_label_names_accept_integration_shapes():
    assert F.concept_ids(["DocType:Item", ("Field:Item.item_code", 0.8)]) == ["DocType:Item", "Field:Item.item_code"]
    assert F.label_names([{"name": "bug"}, "ui"]) == ["bug", "ui"]
    assert F.label_names(None) == []


def test_hash_is_crc32_not_salted_str_hash():
    assert F.hash_feature("w:invoice") == zlib.crc32(b"w:invoice") % F.DIM == 212285


def test_featurize_is_unit_norm_and_deterministic():
    item = {"title": "Invoice total wrong", "body": "Off by one cent", "labels": ["bug"]}
    x = F.featurize(item, ["DocType:Sales Invoice"])
    assert math.isclose(sum(v * v for v in x.values()), 1.0)
    assert len(set(x.values())) == 1
    assert x == F.featurize(dict(item), [("DocType:Sales Invoice", 0.9)])
    assert all(0 <= i < F.DIM for i in x)


def test_featurize_tolerates_missing_fields():
    assert F.featurize({"title": None, "body": None}) == {F.hash_feature("concepts:0"): 1.0}
