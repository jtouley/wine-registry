-- The outside wines closest to the palate, only so many of one producer, without what the owner knows already: the producer with the
-- same grape, or with a blend of the colour of a blend of theirs, bought once. A blend is told by its grapes or by its name, and
-- one blend can have several: Meritage, Bordeaux-style Red Blend. Of a wine whose grape is not known, every wine of the producer
-- in its colour.
with producers as (
    select
        producer,
        {{ normalise("producer") }} as producer_norm
    from {{ ref('corpus') }}
    where producer is not null
    group by producer
)

select
    s.reference_id,
    s.grape_id,
    s.score,
    s.structure_similarity,
    s.note_similarity
from {{ ref('int_outside_scores') }} as s
left join producers as p on s.producer = p.producer
left join {{ ref('ontology_grapes') }} as g on s.grape_id = g.grape_id
where
    not exists (
        select 1
        from {{ ref('int_owned_makers') }} as o
        where
            o.producer_norm = p.producer_norm
            and (
                list_contains(o.known_grapes, s.grape_id)
                or (o.known_colour = s.colour and (o.known_grapes = [] or (g.is_blend and o.is_blend)))
            )
    )
qualify
    row_number() over (
        partition by coalesce(p.producer_norm, s.reference_id) order by s.score desc, s.reference_id asc
    ) <= {{ var("recommendations")["diversity"]["per_producer"] }}
