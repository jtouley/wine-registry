-- The words of what each page says of the taste of a wine on record (macros/review_terms.sql).
select
    d.finding_id as reference_id,
    {{ taste_words(without_other_words("d.taste_words"), "p.words") }} as taste_words
from {{ ref('int_page_readings') }} as d
cross join {{ ref('int_passed_words') }} as p
where d.gives_the_taste_words and d.wine_id is not null
