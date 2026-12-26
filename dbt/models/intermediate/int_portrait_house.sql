-- The reviews of each wine's maker that can be of the wine or stand beside it (macros/portrait.sql).
{{ portrait_house(ref('int_review_words'), ref('int_portrait_subjects')) }}
