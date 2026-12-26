-- What the owner calls each storage unit, and how cold it is there: for each of the two, the latest line that states it.
-- A name is refused when another unit has it, but two computers can each give it to a unit before they know of each
-- other. Then the unit that got it last has it, and mart_review_queue asks for another name for the other one. The same
-- is worked out in Python for whoever asks for a unit by its name (ingest/units.py).
with stated as (
    select
        storage_unit,
        arg_max({{ clean('storage_name') }}, (recorded_at, record_id, {{ clean('storage_name') }})) as stated_name,
        max((recorded_at, record_id)) filter (where {{ clean('storage_name') }} is not null) as named_at,
        arg_max(storage_temp_c, (recorded_at, record_id, storage_temp_c)) filter (where storage_temp_c is not null)
            as storage_temp_c
    from {{ ref('raw_storage_units') }}
    group by storage_unit
)

select
    storage_unit,
    first_value(storage_unit) over (
        partition by {{ name_key('stated_name') }} order by named_at desc nulls last, storage_unit asc
    ) as holder,
    case when storage_unit = holder then stated_name end as storage_name,
    case when stated_name is not null and storage_unit <> holder then holder end as name_taken_by,
    stated_name,
    storage_temp_c
from stated
