-- One row, or none for an empty cellar.
with structure as (
    select
        basis,
        count(distinct wine_id) as wines_used,
    {% for axis in axes() %}
        -- Ordered, so that the sum is the same on every run, to the last digit. Rounding keeps a mean of fives at 5.
    round(
        sum({{ axis }} * weight order by taste_id)
        / sum(weight order by taste_id) filter (where {{ axis }} is not null), 3
    ) as {{ axis }}{{ "," if not loop.last }}
    {% endfor %}
    from {{ ref('int_palate_tastes') }}
    group by basis
)

select
    'owner' as palate_id,
    basis,
    wines_used,
    {% for axis in axes() %}
    {{ axis }},
    {% endfor %}
    {{ structure_vector() }} as structure_vector,
    (
        select cast(list(value order by dimension) as float[256])
        from {{ ref('int_palate_centre') }}
        having count(*) > 0
    ) as note_vector,
    date '{{ var("as_of") }}' as as_of
from structure
