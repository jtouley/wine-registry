-- One row, or none for an empty cellar. Tastings at or above the liking threshold count by how far above it they are;
-- before the first of them, every wine that ever was in the cellar counts the same. One that was only noted as drunk does
-- not: nobody said that it was liked. Nor does one that was ordered and never arrived. A faulty bottle was bought like any
-- other, and what it tasted of counts for nothing.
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
    from {{ ref('fct_tasting_notes') }} as n
    inner join {{ ref('int_wine_enriched') }} as w on w.wine_id = n.wine_id
    where
        n.personal_score_10 >= {{ threshold }} and not n.is_faulty
        -- What a likely colour gives a wine is not known of it, so it says nothing of a taste.
        and not starts_with(w.colour_basis, 'likely')
),

bought as (
    select
        wine_id as taste_id,
        wine_id,
        1 as weight,
        {% for axis in axes() %}
        {{ axis }},
        {% endfor %}
        style_text_sha,
        null as note_text_sha
    from {{ ref('int_wine_enriched') }}
    where
        wine_id in (select wine_id from {{ ref('int_bottle_states') }} where is_current and not {{ never_here("status") }})
        and not starts_with(colour_basis, 'likely')
),

tastes as (
    select 'scored_tastings' as basis, * from liked
    union all by name
    select 'cold_start' as basis, * from bought where not exists (select 1 from liked)
),

-- The ordered sums make the result the same on every run, to the last digit; rounding keeps a mean of fives at 5.
structure as (
    select
        basis,
        count(distinct wine_id) as wines_used,
        {% for axis in axes() %}
        round(
            sum({{ axis }} * weight order by taste_id) / sum(weight order by taste_id) filter (where {{ axis }} is not null), 3
        ) as {{ axis }}{{ "," if not loop.last }}
        {% endfor %}
    from tastes
    group by basis
),

texts as (
    select taste_id, 'note' as part, weight, note_text_sha as text_sha from tastes where note_text_sha is not null
    union all
    select taste_id, 'style' as part, weight, style_text_sha as text_sha from tastes where style_text_sha is not null
),

numbers as (
    select
        t.taste_id,
        t.part,
        t.weight,
        unnest(e.embedding::float[]) as value,
        generate_subscripts(e.embedding::float[], 1) as dimension
    from texts as t
    inner join {{ ref('mart_wine_embeddings') }} as e on e.text_sha = t.text_sha
),

centre as (
    select dimension, sum(value * weight order by taste_id, part) / sum(weight order by taste_id, part) as value
    from numbers
    group by dimension
)

select
    'owner' as palate_id,
    basis,
    wines_used,
    {% for axis in axes() %}
    {{ axis }},
    {% endfor %}
    {{ structure_vector() }} as structure_vector,
    (select list(value order by dimension)::float[256] from centre having count(*) > 0) as note_vector,
    date '{{ var("as_of") }}' as as_of
from structure
