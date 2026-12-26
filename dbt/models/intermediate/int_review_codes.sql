-- What each stored review says, as the codes a portrait counts (macros/review_terms.sql).
with codes as (
    {{ review_codes(ref('int_review_terms')) }}
)

select
    reference_id,
    list(code order by code) as codes
from codes
group by reference_id
