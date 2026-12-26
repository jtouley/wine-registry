-- What each stored review says, as the codes a portrait counts (macros/review_terms.sql).
with notes as ({{ review_words(ref('stg_reference_corpus'), staged('taxonomy_negation')) }})

select reference_id, list(code order by code) as codes
from ({{ review_codes(
    "notes", staged('taxonomy_terms'), staged('taxonomy_words'), staged('taxonomy_negation')
) }})
group by reference_id
