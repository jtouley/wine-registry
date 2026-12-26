-- What the palate rests on, each with its weight. Tastings at or above the liking threshold count by how far above it they are;
-- before the first of them, every wine that ever was in the cellar counts the same. One that was only noted as drunk does
-- not: nobody said that it was liked. Nor does one that was ordered and never arrived. A faulty bottle was bought like any
-- other, and what it tasted of counts for nothing. What a likely colour gives a wine is not known of it, so it says nothing
-- of a taste.
{% set threshold = var("recommendations")["liking_threshold"] %}
with liked as (
    select
        n.note_id as taste_id,
        w.wine_id,
        n.personal_score_10 - {{ threshold }} + 1 as weight,
        -- What was tasted in the glass outranks what the wine's style implies.
        coalesce(n.acidity, w.acidity) as acidity,
        coalesce(n.minerality, w.minerality) as minerality,
        w.body,
        coalesce(n.tannin, w.tannin) as tannin,
        coalesce(n.oak_perception, w.oak_level) as oak_level,
        w.fruit_ripeness,
        w.aromatic_spice,
        w.style_text_sha,
        sha256(n.note_text) as note_text_sha
    from {{ ref('int_tasting_notes') }} as n
    inner join {{ ref('int_wine_enriched') }} as w on n.wine_id = w.wine_id
    where n.personal_score_10 >= {{ threshold }} and not n.is_faulty and not starts_with(w.colour_basis, 'likely')
)

select
    'scored_tastings' as basis,
    taste_id,
    wine_id,
    weight,
    {% for axis in axes() %}
    {{ axis }},
    {% endfor %}
    style_text_sha,
    note_text_sha
from liked
union all by name
select
    'cold_start' as basis,
    w.wine_id as taste_id,
    w.wine_id,
    1 as weight,
    {% for axis in axes() %}
    w.{{ axis }},
    {% endfor %}
    w.style_text_sha,
    cast(null as varchar) as note_text_sha
from {{ ref('int_wine_enriched') }} as w
inner join {{ ref('int_bought_wines') }} as b on w.wine_id = b.wine_id
where b.was_here and not starts_with(w.colour_basis, 'likely') and not exists (select 1 from liked)
