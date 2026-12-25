-- The outside wines closest to what the person likes in wine of that kind. One producer, then one grape, fills only so much of the list.
-- Empty while no review has a vector to compare with the palate's: structure alone is not the score this table promises.
{% set settings = var("recommendations") %}
-- A wine that is on order is bought already, so it is no news either. One whose order came to nothing is.
with owned as (
    select distinct
        {{ normalise("w.producer") }} as producer_norm,
        w.colour,
        -- To leave out what is known already, the usual grapes of its place are good enough.
        case when w.grapes_basis = 'stated' then w.grapes else w.usual_grapes end as grapes,
        len(grapes) > 1 or grapes[1] in (select grape_id from {{ staged('ontology_grapes') }} where is_blend) as is_blend
    from {{ ref('int_wine_enriched') }} as w
    where
        w.producer is not null
        and (
            w.wine_id in (
                select wine_id from {{ ref('int_bottle_states') }} where is_current and status not in ('cancelled', 'arrived_broken')
            )
            or w.wine_id in (select wine_id from {{ ref('fct_tasting_notes') }} where own_bottle)
        )
),

candidates as (
    select
        r.reference_id,
        r.title,
        r.producer,
        r.grape_id,
        r.colour,
        r.appellation_label,
        r.country,
        r.price_usd,
        {{ cosine(distance("r", "t"), "p.lean_vector") }} as structure_similarity,
        {{ cosine("e.embedding", "p.note_vector") }} as note_similarity
    from {{ ref('dim_reference_wines') }} as r
    inner join {{ ref('mart_palate') }} as p on p.wine_kind = {{ wine_kind("r.colour", "false") }}
    inner join {{ ref('int_taste_typical') }} as t on t.wine_kind = p.wine_kind
    left join {{ ref('mart_wine_embeddings') }} as e on e.text_sha = r.text_sha
    where
        r.structure_vector is not null
),

-- Stands in for the note similarity of a wine without a review. The order makes the sum the same on every run.
average as (
    select sum(note_similarity order by reference_id) / count(note_similarity) as note_similarity
    from candidates
    where structure_similarity is not null
),

scored as (
    select
        c.*,
        {{ similarity_score("c.structure_similarity", "coalesce(c.note_similarity, a.note_similarity)") }} as score
    from candidates as c
    cross join average as a
    where c.structure_similarity is not null and a.note_similarity is not null
),

producers as (
    select producer, {{ normalise("producer") }} as producer_norm
    from (select distinct producer from scored where producer is not null)
),

-- Known already: the producer with the same grape, or with a blend of the colour of a blend of theirs, bought once. A blend
-- is told by its grapes or by its name, and one blend can have several: Meritage, Bordeaux-style Red Blend. Of a wine
-- whose grape is not known, every wine of the producer in its colour.
owned_already as (
    select s.reference_id
    from scored as s
    inner join producers as p on p.producer = s.producer
    inner join owned as o on o.producer_norm = p.producer_norm
    left join {{ staged('ontology_grapes') }} as g on g.grape_id = s.grape_id
    where
        list_contains(o.grapes, s.grape_id)
        or (o.colour = s.colour and (o.grapes = [] or (g.is_blend and o.is_blend)))
),

best_of_producer as (
    select s.*
    from scored as s
    left join producers as p on p.producer = s.producer
    where s.reference_id not in (select reference_id from owned_already)
    qualify row_number() over (
        partition by coalesce(p.producer_norm, s.reference_id) order by s.score desc, s.reference_id
    ) <= {{ settings["diversity"]["per_producer"] }}
),

best_of_grape as (
    select *
    from best_of_producer
    qualify row_number() over (partition by grape_id order by score desc, reference_id)
        <= {{ settings["diversity"]["per_grape"] }}
)

select
    reference_id,
    row_number() over (order by score desc, reference_id) as rank,
    title,
    producer,
    grape_id,
    appellation_label,
    country,
    price_usd,
    score,
    structure_similarity,
    note_similarity
from best_of_grape
qualify rank <= {{ settings["shortlist"] }}
