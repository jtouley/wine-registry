-- The wines on record as taste compares them: reds, whites and the rest apart, and each axis as its distance from the
-- average wine of that kind, in standard deviations.
select
    w.wine_id,
    {{ wine_kind("w.colour", "w.is_sparkling") }} as wine_kind,
    {{ normalise("w.producer") }} as producer,
    w.style_text_sha,
    {{ distance("w", "t") }} as distance
from {{ ref('int_wine_enriched') }} as w
left join {{ ref('int_taste_typical') }} as t on t.wine_kind = {{ wine_kind("w.colour", "w.is_sparkling") }}
