-- What each stored review says, as the codes a portrait counts (macros/review_terms.sql).
with texts as ({{ without(ref('corpus'), var("not_tastes")) }}),

notes as ({{ review_words("texts", ref('taxonomy_negation')) }})

select reference_id, list(code order by code) as codes
from ({{ review_codes(
    "notes", ref('taxonomy_terms'), ref('taxonomy_words'), ref('taxonomy_negation')
) }})
group by reference_id
