-- The event log replayed: the state of each bottle after each of its events. A field an event leaves out keeps its
-- value, except that the slot and the temperature of one storage unit do not follow the bottle to another.
with ordered as (
    select
        *,
        -- Events written together can share a time: a bottle is then acquired first and drunk last.
        row_number() over (
            partition by bottle_id
            order by
                occurred_at,
                case event_type when 'acquired' then 0 when 'moved' then 1 when 'corrected' then 1 when 'opened' then 2 else 3 end,
                recorded_at,
                event_id
        )::integer as event_seq,
        case
            when event_type = 'acquired' then 'in_cellar'
            when event_type not in ('moved', 'corrected') then event_type
        end as new_status
    from {{ ref('raw_bottle_events') }}
),

carried as (
    select
        * replace (
            {% for field in ["wine_id", "photo_sha256", "storage_unit", "merchant", "purchase_price_usd", "purchase_date", "provenance_risk"] %}
            last_value({{ field }} ignore nulls) over so_far as {{ field }}{{ "," if not loop.last }}
            {% endfor %}
        ),
        last_value(new_status ignore nulls) over so_far as status
    from ordered
    window so_far as (partition by bottle_id order by event_seq rows between unbounded preceding and current row)
),

placed as (
    select
        *,
        lag(status) over in_order as prior_status,
        lag(storage_unit) over in_order as prior_unit,
        event_seq = max(event_seq) over (partition by bottle_id) as is_current
    from carried
    window in_order as (partition by bottle_id order by event_seq)
),

stays as (
    select
        *,
        count(*) filter (where prior_unit <> storage_unit) over (partition by bottle_id order by event_seq) as stay
    from placed
)

select
    event_id,
    bottle_id,
    event_seq,
    event_type,
    occurred_at,
    wine_id,
    photo_sha256,
    storage_unit,
    coalesce(last_value(storage_temp_c ignore nulls) over this_stay, {{ var("default_storage_temp_c") }})::double as storage_temp_c,
    last_value(rack_slot ignore nulls) over this_stay as rack_slot,
    merchant,
    purchase_price_usd,
    purchase_date,
    provenance_risk,
    prior_status,
    status,
    is_current
from stays
window this_stay as (partition by bottle_id, stay order by event_seq rows between unbounded preceding and current row)
