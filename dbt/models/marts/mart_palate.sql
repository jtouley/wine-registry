-- One row for each kind of wine that something is known about, or none: buying, owning or trying a wine says nothing.
{% set weights = var("recommendations")["taste"]["profile"] %}
with leans as (
    select
        wine_kind,
        [
            {%- for axis in axes() -%}
            coalesce(max(lean) filter (where term = '{{ axis }}'), 0){{ ", " if not loop.last }}
            {%- endfor -%}
        ]::float[7] as lean_vector
    from {{ ref('mart_taste_leanings') }}
    where about = 'axis'
    group by wine_kind
),

evidence as (
    select wine_kind, evidence_id, max(weight) as weight
    from {{ ref('int_taste_evidence') }}
    where about = 'axis'
    group by wine_kind, evidence_id
),

counted as (
    select wine_kind, count(*) as aspects_used, sum(weight order by evidence_id) as weight from evidence group by wine_kind
),

-- The styles, in words, of the wines, grapes and places they liked.
numbers as (
    select
        e.wine_kind,
        e.evidence_id,
        e.term,
        e.weight,
        unnest(v.embedding::float[]) as value,
        generate_subscripts(v.embedding::float[], 1) as dimension
    from {{ ref('int_taste_evidence') }} as e
    inner join {{ ref('mart_wine_embeddings') }} as v on v.text_sha = e.term
    where e.about = 'notes' and e.push > 0
),

centre as (
    select
        wine_kind,
        dimension,
        sum(value * weight order by evidence_id, term) / sum(weight order by evidence_id, term) as value
    from numbers
    group by wine_kind, dimension
),

notes as (
    select wine_kind, list(value order by dimension)::float[256] as note_vector from centre group by wine_kind
)

select
    l.wine_kind,
    c.aspects_used,
    round(c.weight / (c.weight + {{ weights["doubt"]["axis"] }}), 3)::double as known,
    l.lean_vector,
    t.average as average_vector,
    t.spread as spread_vector,
    n.note_vector,
    date '{{ var("as_of") }}' as as_of
from leans as l
inner join counted as c on c.wine_kind = l.wine_kind
inner join {{ ref('int_taste_typical') }} as t on t.wine_kind = l.wine_kind
left join notes as n on n.wine_kind = l.wine_kind
