-- The centre of what was written on the wines the palate rests on, number by number: of the tastings' notes and of the texts on the
-- wines' styles. The ordered sums make the result the same on every run, to the last digit.
with texts as (
    select
        taste_id,
        'note' as part,
        weight,
        note_text_sha as text_sha
    from {{ ref('int_palate_tastes') }}
    where note_text_sha is not null
    union all by name
    select
        taste_id,
        'style' as part,
        weight,
        style_text_sha as text_sha
    from {{ ref('int_palate_tastes') }}
    where style_text_sha is not null
)

select
    n.dimension,
    sum(n.value * t.weight order by t.taste_id, t.part) / sum(t.weight order by t.taste_id, t.part) as value
from texts as t
inner join {{ ref('embeddings') }} as e on t.text_sha = e.text_sha
cross join unnest(cast(e.embedding as float[])) with ordinality as n (value, dimension)
group by n.dimension
