-- The terms that stand in what each page says of a taste (macros/review_terms.sql).
{{ found_terms(ref('int_page_texts'), "taste_words", ["axis", "word"]) }}
