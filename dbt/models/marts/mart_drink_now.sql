{% set after_peak = var("after_peak") %}
with bottles as (
    select
        c.*,
        b.last_opened_at as opened_at,
        year(c.as_of) as this_year,
        c.status = 'opened' as is_open,
        coalesce(c.provenance_risk = 'retail_warm_shelf', false) as at_risk,
        coalesce(c.drink_status = 'PAST_PEAK', false) as is_past,
        w.vintage_status,
        w.appellation_id,
        w.lacks_grape,
        w.unknown_grapes,
        coalesce(d.published_note, d.grape_note) as whose_note,
        -- A year the owner did not state is called what it is.
        case when c.peak_start_is_estimate then 'estimated peak' else 'peak' end as peak_from,
        case when c.peak_end_is_estimate then 'estimated peak' else 'peak' end as peak_to,
        case
            when c.window_source = 'published' then 'published window'
            when c.drink_by_is_estimate then 'estimated window'
            else 'window'
        end as window_to,
        -- Who publishes one window says when to drink a wine, and nothing of a peak inside it.
        c.window_source = 'published' and c.peak_start = c.drink_from and c.peak_end = c.drink_by as has_no_peak,
        w.serve_temp_min_c,
        w.serve_temp_max_c,
        w.serve_temp_basis,
        w.decant_minutes,
        -- A style without a decanting time has none at any age, and what somebody stated of the wine stands.
        coalesce(
            year(c.as_of) > c.peak_end
            and list_contains({{ after_peak["colours"] }}, c.colour)
            and w.decant_minutes > 0
            and not w.decant_is_stated,
            false
        ) as serve_as_old,
        w.glass,
        'taste it before you serve it, and have a backup bottle.' as with_a_backup,
        {{ quoted(after_peak["advice"]) }} as advice
    from {{ ref('mart_cellar_current') }} as c
    left join {{ ref('int_wine_enriched') }} as w on w.wine_id = c.wine_id
    left join {{ ref('int_drink_windows') }} as d on d.wine_id = c.wine_id
    inner join {{ ref('int_bottles') }} as b on c.bottle_id = b.bottle_id
)

select
    bottle_id,
    row_number() over (
        order by
            is_open desc,
            case when is_open then opened_at end asc nulls last,
            at_risk desc,
            is_past desc,
            -- A bottle nothing is known about may be ready, one that is on hold is not.
            coalesce(drink_status = 'HOLD', false) asc,
            drink_by asc nulls last,
            peak_end asc nulls last,
            bottle_id asc
    ) as queue_position,
    wine_id,
    display_name,
    colour,
    colour_basis,
    drink_status,
    case
        when is_open or at_risk or is_past then 'DRINK_IMMEDIATELY'
        when drink_status = 'DRINK_SOON' or (drink_status = 'PEAK' and peak_end = this_year) then 'DRINK_WITHIN_A_YEAR'
        when drink_status in ('PEAK', 'EARLY_WINDOW') then 'ENJOY_NOW'
        when drink_status = 'HOLD' then 'HOLD'
        else 'UNKNOWN'
    end as urgency_tier,
    cast(drink_by - this_year as integer) as years_left,
    drink_by,
    drink_by_is_estimate,
    window_source,
    storage_unit,
    rack_slot,
    storage_temp_c,
    storage_temp_basis,
    serve_temp_min_c,
    serve_temp_max_c,
    round(serve_temp_min_c * 9 / 5 + 32, 1) as serve_temp_min_f,
    round(serve_temp_max_c * 9 / 5 + 32, 1) as serve_temp_max_f,
    serve_temp_basis,
    case
        when serve_as_old then {{ "null" if after_peak["decant_minutes"] is none else after_peak["decant_minutes"] }}
        else decant_minutes
    end as decant_minutes,
    glass,
    concat_ws(' ', case
        when is_open and opened_at is null then 'Open, nobody said since when: finish it first.'
        when is_open then 'Open since ' || strftime({{ local('opened_at') }}, '%Y-%m-%d') || ': finish it first.'
        when at_risk and is_past
            then
                'It stood on a warm shop shelf before it was bought, and its ' || window_to
                || ' ended in ' || drink_by || '.'
        when at_risk then 'It stood on a warm shop shelf before it was bought, so it may have aged early.'
        when is_past then 'Its ' || window_to || ' ended in ' || drink_by || '.'
        when drink_status = 'DRINK_SOON'
            then
                'Its ' || peak_to || ' ended in ' || peak_end
                || ' and its ' || window_to || ' ends in ' || drink_by || '.'
        when drink_status = 'PEAK' and peak_end = this_year
            then 'This is the last year of its ' || case when has_no_peak then window_to else peak_to end || '.'
        when drink_status = 'PEAK' and has_no_peak then 'In its ' || window_to || ' until ' || drink_by || '.'
        when drink_status = 'PEAK' then 'At its ' || peak_to || ' until ' || peak_end || '.'
        when drink_status = 'EARLY_WINDOW'
            then
                'Ready to drink' || case when drink_from_is_estimate then ' by the estimate' else '' end
                || '; its ' || peak_from || ' starts in ' || peak_start || '.'
        when drink_status = 'HOLD' and drink_from_is_estimate
            then 'By the estimate it is not ready before ' || drink_from || '.'
        when drink_status = 'HOLD' then 'Not ready before ' || drink_from || '.'
        when vintage_status = 'unknown' and colour is null
            then 'No drinking window: its vintage and its colour are not known.'
        when vintage_status = 'unknown' then 'No drinking window: its vintage is not known.'
        when vintage_status = 'non_vintage' then 'No drinking window: it is a non-vintage wine.'
        when vintage_status = 'not_on_label' then 'No drinking window: its label states no year.'
        when appellation is null then 'No drinking window: it has no appellation on record.'
        when appellation_id is null then 'No drinking window: its appellation is not in the ontology.'
        when lacks_grape and unknown_grapes <> []
            then
                'No drinking window: the grape on record, ' || {{ names_of('unknown_grapes') }}
                || ', is not one the ontology knows.'
        when colour is null then 'No drinking window: its colour is not known.'
        when is_sparkling then 'No drinking window: no ageing curve covers this sparkling wine.'
        when lacks_grape then 'No drinking window: nobody stated its grape.'
        else 'No drinking window: no ageing curve covers this wine.'
    end, case when not is_open and not at_risk then whose_note end) as reason,
    case
        when not is_open
            then
                nullif(concat_ws(
                    ' ',
                    case
                        when at_risk then 'Watch for premature oxidation: ' || with_a_backup
                        when is_past and drink_by_is_estimate
                            then 'By the estimate it may have faded: ' || with_a_backup
                        when is_past then 'It may have faded: ' || with_a_backup
                    end,
                    case
                        when serve_as_old and peak_end_is_estimate then 'By the estimate its peak is over. ' || advice
                        when serve_as_old then 'Its peak is over. ' || advice
                    end
                ), '')
    end as serving_warning,
    as_of
from bottles
