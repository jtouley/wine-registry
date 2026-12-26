-- The outside wines closest to the palate. One producer, then one grape, fills only so much of the list.
{% set settings = var("recommendations") %}
with best_of_grape as (
    select *
    from {{ ref('int_best_of_producer') }}
    qualify
        row_number() over (partition by grape_id order by score desc, reference_id asc)
        <= {{ settings["diversity"]["per_grape"] }}
)

select
    b.reference_id,
    row_number() over (order by b.score desc, b.reference_id asc) as rank,
    r.title,
    r.producer,
    b.grape_id,
    r.appellation_label,
    r.country,
    r.price_usd,
    b.score,
    b.structure_similarity,
    b.note_similarity
from best_of_grape as b
inner join {{ ref('dim_reference_wines') }} as r on b.reference_id = r.reference_id
qualify rank <= {{ settings["shortlist"] }}
