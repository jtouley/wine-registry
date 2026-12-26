-- The terms that stand in each stored review, for its codes (macros/review_terms.sql).
{{ found_terms(ref('int_review_texts'), "taste_words", ["axis", "word"]) }}
