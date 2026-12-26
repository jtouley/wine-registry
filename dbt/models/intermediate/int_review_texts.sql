-- The words of each stored review (macros/review_terms.sql): as they are, and without what only looks like a taste.
select
    c.reference_id,
    {{ taste_words("c.note_text", "p.words") }} as words,
    {{ taste_words(without_other_words("c.note_text"), "p.words") }} as taste_words
from {{ ref('corpus') }} as c
cross join {{ ref('int_passed_words') }} as p
where c.note_text is not null
