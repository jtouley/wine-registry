-- The terms of the structure that stand in each stored review, taken as it is written (macros/review_terms.sql).
{{ found_terms(ref('int_review_texts'), "words", ["axis"]) }}
