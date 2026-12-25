-- What the owner calls each storage unit, and how cold it is there: for each of the two, the latest line that states it.
-- A name is refused when another unit has it, but two computers can each give it to a unit before they know of each
-- other. Then the unit that got it last has it, and mart_review_queue asks for another name for the other one. The same
-- is worked out in Python for whoever asks for a unit by its name (ingest/units.py).
with in_order as (
    select *, row_number() over (order by recorded_at, record_id) as place
    from {{ ref('raw_storage_units') }}
),

stated as (
    select
        storage_unit,
        arg_max({{ clean('storage_name') }}, place) as stated_name,
        max(place) filter (where {{ clean('storage_name') }} is not null) as named_at,
        arg_max(storage_temp_c, place) as storage_temp_c
    from in_order
    group by storage_unit
),

compared as (
    select
        *,
        -- Case, accents and signs make no difference.
        first_value(storage_unit) over (
            partition by {{ spaced_words('strip_accents(stated_name)') }} order by named_at desc nulls last
        ) as holder
    from stated
)

select
    storage_unit,
    case when storage_unit = holder then stated_name end as storage_name,
    case when stated_name is not null and storage_unit <> holder then holder end as name_taken_by,
    stated_name,
    storage_temp_c
from compared
