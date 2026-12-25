-- A note on each storage unit (mart_memory_notes): its name, its temperature, how many bottles it holds, and what it was before.
{% set today = "date '" ~ var("as_of") ~ "'" %}
with bottles as (
    select storage_unit, count(*) as bottles
    from {{ ref('fct_cellar_inventory') }}
    where is_current and status in ('in_cellar', 'opened') and storage_unit is not null
    group by storage_unit
),

-- A unit in one version: its name and its temperature.
units as (
    select
        h.*,
        concat_ws(', ', {{ in_quotes("h.storage_name", 40) }}, format('{:g} °C', h.storage_temp_c)) as said,
        coalesce({{ quotation("h.words") }}, 'Their exact words were not kept.') as in_words,
        coalesce(b.bottles, 0) || case when b.bottles = 1 then ' bottle' else ' bottles' end as bottles
    from {{ ref('dim_storage_unit_history') }} as h
    left join bottles as b on b.storage_unit = h.storage_unit
)

select
    'place-' || replace(storage_unit, '_', '-') as name,
    'place' as kind,
    'owner' as whose,
    true as counts,
    'Where bottles stand: ' || {{ shortened("replace(storage_unit, '_', ' ')", 40) }} || ', ' || any_value(said) filter (is_current) || ' since '
    || {{ day_of(local("any_value(valid_from) filter (is_current)")) }} || ', ' || any_value(bottles) || '.'
    || case when count(*) > 1 then ' Read for what it was before.' else '' end as index_line,
    {{ local("any_value(valid_from) filter (is_current)") }}::date as since,
    concat_ws(
        chr(10),
        any_value({{ sentence("'Since ' || " ~ day_of(local("valid_from")) ~ " || ': ' || said") }} || ' ' || in_words)
        filter (is_current),
        'On ' || {{ day_of(today) }} || ' it holds ' || any_value(bottles) || '.',
        string_agg(
            'Before: ' || said || ', from ' || {{ day_of(local("valid_from")) }} || ' to ' || {{ day_of(local("valid_to")) }}
            || '. ' || in_words,
            chr(10) order by valid_from desc
        ) filter (not is_current)
    ) as body,
    list('raw_storage_units/' || record_id order by valid_from desc) as made_from
from units
group by storage_unit
